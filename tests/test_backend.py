"""Backend tests without Decky: a stub `decky` module plus a private tmux socket.

Run: python3 -m unittest discover -s tests -v
"""

import asyncio
import json
import logging
import os
import shutil
import sys
import tempfile
import types
import unittest

import aiohttp

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "py_modules"))

_tmp = tempfile.mkdtemp(prefix="decky-terminal-test-")
decky_stub = types.ModuleType("decky")
decky_stub.logger = logging.getLogger("decky-test")
decky_stub.DECKY_PLUGIN_SETTINGS_DIR = os.path.join(_tmp, "settings")
decky_stub.DECKY_PLUGIN_RUNTIME_DIR = os.path.join(_tmp, "runtime")
decky_stub.DECKY_PLUGIN_DIR = os.path.join(_tmp, "plugin")
os.makedirs(decky_stub.DECKY_PLUGIN_DIR)
os.makedirs(decky_stub.DECKY_PLUGIN_SETTINGS_DIR)
decky_stub.events = []


async def _emit(event, *args):
    decky_stub.events.append((event, args))


decky_stub.emit = _emit
sys.modules["decky"] = decky_stub

from decky_terminal import DeckyTerminal, tmux as tmux_mod  # noqa: E402
from decky_terminal.terminal import OutputScanner, Terminal  # noqa: E402

tmux_mod.SOCKET_NAME = "decky-terminal-test-%d" % os.getpid()


def tearDownModule():
    shutil.rmtree(_tmp, ignore_errors=True)
    socket = os.path.join("/tmp", "tmux-%d" % os.getuid(), tmux_mod.SOCKET_NAME)
    if os.path.exists(socket):
        os.remove(socket)


async def wait_for(predicate, timeout=5.0):
    deadline = asyncio.get_running_loop().time() + timeout
    while asyncio.get_running_loop().time() < deadline:
        if predicate():
            return True
        await asyncio.sleep(0.05)
    return predicate()


class Client:
    """What the terminal page does: a WebSocket on the private I/O server."""

    def __init__(self):
        self.out = []
        self.close_code = None

    async def open(self, dt, terminal_id, protocol=None):
        endpoint = dt.get_io_endpoint()
        self.session = aiohttp.ClientSession()
        self.ws = await self.session.ws_connect(
            "http://127.0.0.1:%d/terminal/%s" % (endpoint["port"], terminal_id),
            protocols=[protocol or endpoint["protocol"]],
        )
        self.reader = asyncio.ensure_future(self._read())
        return self

    async def _read(self):
        async for msg in self.ws:
            if msg.type == aiohttp.WSMsgType.TEXT:
                self.out.append(msg.data)
        self.close_code = self.ws.close_code

    def text(self):
        return "".join(self.out)

    async def send(self, **message):
        await self.ws.send_str(json.dumps(message))

    async def close(self):
        await self.ws.close()
        await self.session.close()


class ScannerTest(unittest.TestCase):
    def test_bell_outside_osc(self):
        self.assertEqual(OutputScanner().feed(b"hi\x07"), (1, None))

    def test_bel_terminating_title_is_not_a_bell(self):
        self.assertEqual(OutputScanner().feed(b"\x1b]0;Claude Code\x07"), (0, "Claude Code"))

    def test_st_terminator_and_split_chunks(self):
        s = OutputScanner()
        self.assertEqual(s.feed(b"\x1b]2;sp"), (0, None))
        self.assertEqual(s.feed(b"lit \xe2\x9c"), (0, None))
        self.assertEqual(s.feed(b"\xbb\x1b\\\x07"), (1, "split \u273b"))

    def test_bel_inside_dcs_ignored(self):
        self.assertEqual(OutputScanner().feed(b"\x1bPtmux;\x07\x1b\\"), (0, None))

    def test_other_osc_is_not_a_title(self):
        self.assertEqual(OutputScanner().feed(b"\x1b]9;notify\x07"), (0, None))


@unittest.skipIf(shutil.which("tmux") is None, "tmux not installed")
class TmuxSessionTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        decky_stub.events.clear()
        self.clients = []
        self.dt = DeckyTerminal()
        await self.dt.setup()
        self.assertIsNotNone(self.dt.tmux)

    async def asyncTearDown(self):
        for client in self.clients:
            await client.close()
        await self.dt.unload()
        await self.dt.tmux.kill_server()

    async def connect(self, tid):
        client = await Client().open(self.dt, tid)
        self.clients.append(client)
        await client.send(r=[30, 100])
        await client.send(refresh=True)
        return client

    async def start(self):
        tid = await self.dt.create_terminal()
        return tid, self.dt.get_terminal(tid), await self.connect(tid)

    async def test_unicode_path_bell_title_resize(self):
        tid, term, client = await self.start()

        await client.send(i="printf 'h\\303\\251llo \\342\\234\\273\\n'; command -v claude || echo NO-CLAUDE\r")
        self.assertTrue(await wait_for(lambda: "héllo ✻" in client.text()), client.text()[-500:])
        expected = os.path.expanduser("~/.local/bin/claude")
        if os.path.exists(expected):
            self.assertTrue(await wait_for(lambda: expected in client.text()), client.text()[-500:])
        self.assertNotIn("\ufffd", client.text())

        await client.send(i="printf '\\033]2;my-title\\007'; printf '\\a'\r")
        self.assertTrue(await wait_for(lambda: term.title == "my-title"), term.title)
        self.assertTrue(await wait_for(lambda: ("terminal_bell", (tid,)) in decky_stub.events))

        rc, size = await self.dt.tmux.run(
            "list-windows", "-t", "=" + self.dt.tmux.session_name(tid), "-F", "#{window_width}x#{window_height}"
        )
        self.assertEqual(size.strip(), "100x30")

        rc, env = await self.dt.tmux.run("show-environment", "-g")
        self.assertNotIn("LD_LIBRARY_PATH", env)

    async def test_nothing_goes_through_decky_events(self):
        tid, term, client = await self.start()
        await client.send(i="echo secret-token-123\r")
        self.assertTrue(await wait_for(lambda: "secret-token-123" in client.text()))
        await client.send(i="printf '\\033]2;my secret task\\007'; printf '\\a'\r")
        self.assertTrue(await wait_for(lambda: any(e == "terminal_bell" for e, _ in decky_stub.events)))
        # Decky logs event arguments verbatim: only ids may pass through it
        for event, args in decky_stub.events:
            self.assertFalse(event.startswith("terminal_output"), event)
            self.assertNotIn("secret", json.dumps(args))

    async def test_binary_frames_are_raw_pty_input(self):
        tid, term, client = await self.start()
        await client.ws.send_bytes(b"echo bin-\xc3\xb6k\r")
        self.assertTrue(await wait_for(lambda: "bin-ök" in client.text()), client.text()[-300:])

    async def test_view_opened_later_gets_terminal_modes(self):
        tid, term, client = await self.start()
        # an app turns on mouse tracking and bracketed paste, like Claude Code
        await client.send(i="printf '\\033[?1003h\\033[?1006h\\033[?2004h'; echo modes-on; sleep 30\r")
        self.assertTrue(await wait_for(lambda: "modes-on" in client.text()), client.text()[-300:])
        first_pid = term.process.pid

        # the page is opened again: a blank xterm that has to learn the modes
        view = await self.connect(tid)
        for mode in ("\x1b[?1003h", "\x1b[?1006h", "\x1b[?2004h"):
            self.assertTrue(await wait_for(lambda: mode in view.text()), repr(view.text()[-300:]))
        self.assertTrue(await wait_for(lambda: "modes-on" in view.text()))

        # exactly one client of ours: the old one is gone, the session kept running
        self.assertNotEqual(term.process.pid, first_pid)
        rc, clients = await self.dt.tmux.run("list-clients", "-t", "=" + self.dt.tmux.session_name(tid))
        self.assertEqual(len(clients.strip().splitlines()), 1, clients)
        rc, cmd = await self.dt.tmux.run(
            "display", "-p", "-t", "=" + self.dt.tmux.session_name(tid) + ":", "#{pane_current_command}"
        )
        self.assertEqual(cmd.strip(), "sleep")

    async def test_rejects_wrong_secret_and_unknown_terminal(self):
        tid, _, _ = await self.start()
        with self.assertRaises(aiohttp.WSServerHandshakeError) as ctx:
            await Client().open(self.dt, tid, protocol="dt.wrong")
        self.assertEqual(ctx.exception.status, 403)

        client = await Client().open(self.dt, "does-not-exist")
        self.clients.append(client)
        self.assertTrue(await wait_for(lambda: client.close_code is not None))
        self.assertEqual(client.close_code, 4404)

    async def test_session_survives_plugin_restart(self):
        tid, term, client = await self.start()
        await client.send(i="export MARK=persist-42; echo ready-$MARK\r")
        self.assertTrue(await wait_for(lambda: "ready-persist-42" in client.text()))

        started = asyncio.get_running_loop().time()
        await self.dt.unload()  # Decky stops the plugin, with the page still connected
        self.assertLess(asyncio.get_running_loop().time() - started, 3.0)
        self.assertTrue(await wait_for(lambda: client.close_code is not None))
        self.assertTrue(await self.dt.tmux.has_session(tid))

        self.dt = DeckyTerminal()
        await self.dt.setup()  # Decky starts it again, with a new port and secret
        self.assertIsNotNone(self.dt.get_terminal(tid))
        restored = await self.connect(tid)
        self.assertTrue(await wait_for(lambda: "ready-persist-42" in restored.text()), restored.text()[-500:])

        await restored.send(i="echo still-$MARK\r")
        self.assertTrue(await wait_for(lambda: "still-persist-42" in restored.text()))

    async def test_uninstall_hook_keeps_sessions_for_updates(self):
        tid, _, _ = await self.start()
        # Decky runs the uninstall hook before an update; the plugin dir comes back
        await self.dt.uninstall(cleanup_delay=0.5)
        await asyncio.sleep(1.2)
        self.assertTrue(await self.dt.tmux.has_session(tid))

        # a real removal: the plugin dir is gone when the watchdog checks
        decky_stub.DECKY_PLUGIN_DIR = os.path.join(_tmp, "removed-plugin")
        try:
            await self.dt.uninstall(cleanup_delay=0.5)
            await asyncio.sleep(1.2)
            self.assertFalse(await self.dt.tmux.has_session(tid))
        finally:
            decky_stub.DECKY_PLUGIN_DIR = os.path.join(_tmp, "plugin")

    async def test_exit_and_remove(self):
        tid, term, client = await self.start()
        await client.send(i="exit\r")
        self.assertTrue(await wait_for(lambda: term.completed))
        self.assertFalse(await self.dt.tmux.has_session(tid))

        tid2, _, client2 = await self.start()
        await self.dt.remove_terminal(tid2)
        self.assertFalse(await self.dt.tmux.has_session(tid2))
        self.assertIsNone(self.dt.get_terminal(tid2))
        self.assertTrue(await wait_for(lambda: client2.close_code == 4404))


class FakeSocket:
    closed = False

    def __init__(self):
        self.out = []

    async def send_str(self, data):
        self.out.append(data)

    async def close(self, code=1000, message=b""):
        self.closed = True


class DirectModeTest(unittest.IsolatedAsyncioTestCase):
    async def test_direct_shell_with_split_utf8(self):
        from decky_terminal import environment

        term = Terminal(
            "direct-1",
            ["/bin/bash", "-l"],
            env=environment.terminal_env(),
            cwd=environment.home_dir(),
            tmux=None,
        )
        sock = FakeSocket()
        term.attach(sock)
        await term.start()
        await term.send_input("printf '\\342\\234'; sleep 0.2; printf '\\273 done\\n'\r")
        self.assertTrue(await wait_for(lambda: "✻ done" in "".join(sock.out)), "".join(sock.out)[-300:])
        self.assertNotIn("\ufffd", "".join(sock.out))
        await term.shutdown()
        self.assertIsNone(term.master_fd)


if __name__ == "__main__":
    unittest.main()
