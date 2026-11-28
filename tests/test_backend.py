"""Backend tests without Decky: a stub `decky` module plus a private tmux socket.

Run: python3 -m unittest discover -s tests -v
"""

import asyncio
import logging
import os
import shutil
import sys
import tempfile
import types
import unittest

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


def output_of(terminal_id):
    return "".join(
        args[0] for event, args in decky_stub.events if event == "terminal_output#" + terminal_id
    )


async def wait_for(predicate, timeout=5.0):
    deadline = asyncio.get_running_loop().time() + timeout
    while asyncio.get_running_loop().time() < deadline:
        if predicate():
            return True
        await asyncio.sleep(0.05)
    return predicate()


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
        self.dt = DeckyTerminal()
        await self.dt.setup()
        self.assertIsNotNone(self.dt.tmux)

    async def asyncTearDown(self):
        await self.dt.unload()
        await self.dt.tmux.kill_server()

    async def start(self):
        tid = await self.dt.create_terminal()
        term = self.dt.get_terminal(tid)
        term.subscribe()
        await term.change_window_size(30, 100)
        await term.send_current_buffer()
        return tid, term

    async def test_unicode_path_bell_title_resize(self):
        tid, term = await self.start()

        await term.send_input("printf 'h\\303\\251llo \\342\\234\\273\\n'; command -v claude || echo NO-CLAUDE\r")
        self.assertTrue(await wait_for(lambda: "héllo ✻" in output_of(tid)), output_of(tid)[-500:])
        expected = os.path.expanduser("~/.local/bin/claude")
        if os.path.exists(expected):
            self.assertTrue(await wait_for(lambda: expected in output_of(tid)), output_of(tid)[-500:])
        self.assertNotIn("\ufffd", output_of(tid))

        await term.send_input("printf '\\033]2;my-title\\007'; printf '\\a'\r")
        self.assertTrue(await wait_for(lambda: term.title == "my-title"), term.title)
        self.assertTrue(
            await wait_for(lambda: any(e == "terminal_bell" for e, _ in decky_stub.events))
        )

        rc, size = await self.dt.tmux.run(
            "list-windows", "-t", "=" + self.dt.tmux.session_name(tid), "-F", "#{window_width}x#{window_height}"
        )
        self.assertEqual(size.strip(), "100x30")

        rc, env = await self.dt.tmux.run("show-environment", "-g")
        self.assertNotIn("LD_LIBRARY_PATH", env)

    async def test_session_survives_plugin_restart(self):
        tid, term = await self.start()
        await term.send_input("export MARK=persist-42; echo ready-$MARK\r")
        self.assertTrue(await wait_for(lambda: "ready-persist-42" in output_of(tid)))

        await self.dt.unload()  # Decky stops the plugin
        self.assertTrue(await self.dt.tmux.has_session(tid))

        decky_stub.events.clear()
        self.dt = DeckyTerminal()
        await self.dt.setup()  # Decky starts it again
        restored = self.dt.get_terminal(tid)
        self.assertIsNotNone(restored)
        restored.subscribe()
        await restored.change_window_size(30, 100)
        await restored.send_current_buffer()
        self.assertTrue(await wait_for(lambda: "ready-persist-42" in output_of(tid)), output_of(tid)[-500:])

        await restored.send_input("echo still-$MARK\r")
        self.assertTrue(await wait_for(lambda: "still-persist-42" in output_of(tid)))

    async def test_uninstall_hook_keeps_sessions_for_updates(self):
        tid, _ = await self.start()
        # Decky runs the uninstall hook before an update; the plugin dir comes back
        await self.dt.uninstall(cleanup_delay=0.5)
        await asyncio.sleep(1.2)
        self.assertTrue(await self.dt.tmux.has_session(tid))

        # a real removal: the plugin dir is gone when the watchdog checks
        decky_stub.DECKY_PLUGIN_DIR = os.path.join(_tmp, "removed-plugin")
        try:
            await self.dt.uninstall(cleanup_delay=0.5)
            self.assertTrue(await wait_for(lambda: False, timeout=1.2) is False)
            self.assertFalse(await self.dt.tmux.has_session(tid))
        finally:
            decky_stub.DECKY_PLUGIN_DIR = os.path.join(_tmp, "plugin")

    async def test_exit_and_remove(self):
        tid, term = await self.start()
        await term.send_input("exit\r")
        self.assertTrue(await wait_for(lambda: term.completed))
        self.assertFalse(await self.dt.tmux.has_session(tid))

        tid2, _ = await self.start()
        await self.dt.remove_terminal(tid2)
        self.assertFalse(await self.dt.tmux.has_session(tid2))
        self.assertIsNone(self.dt.get_terminal(tid2))


class DirectModeTest(unittest.IsolatedAsyncioTestCase):
    async def test_direct_shell_with_split_utf8(self):
        decky_stub.events.clear()
        from decky_terminal import environment

        term = Terminal(
            "direct-1",
            ["/bin/bash", "-l"],
            env=environment.terminal_env(),
            cwd=environment.home_dir(),
            tmux=None,
        )
        term.subscribe()
        await term.start()
        await term.send_input("printf '\\342\\234'; sleep 0.2; printf '\\273 done\\n'\r")
        self.assertTrue(await wait_for(lambda: "✻ done" in output_of("direct-1")), output_of("direct-1")[-300:])
        self.assertNotIn("\ufffd", output_of("direct-1"))
        await term.shutdown()
        self.assertIsNone(term.master_fd)


if __name__ == "__main__":
    unittest.main()
