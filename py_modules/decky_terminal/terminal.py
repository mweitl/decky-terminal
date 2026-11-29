import asyncio
import codecs
import errno
import fcntl
import os
import pty
import signal
import struct
import termios
import time
from typing import Awaitable, Callable, Dict, List, Optional, Set, Tuple

import decky

from .tmux import Tmux

READ_CHUNK = 65536
READ_BUDGET = 262144
REPLAY_LIMIT = 262144
BELL_THROTTLE_SECONDS = 3.0
OSC_LIMIT = 4096


class OutputScanner:
    """Finds terminal bells and OSC 0/2 titles in a raw output stream.

    BEL also terminates OSC strings (e.g. window titles), so only a BEL outside
    of an escape string counts as a bell. State is kept across chunks.
    """

    NORMAL, ESC, OSC, OSC_ESC, STRING, STRING_ESC = range(6)

    def __init__(self):
        self.state = self.NORMAL
        self.osc = bytearray()

    def feed(self, data: bytes) -> Tuple[int, Optional[str]]:
        bells = 0
        title = None

        for b in data:
            st = self.state
            if st == self.NORMAL:
                if b == 0x1B:
                    self.state = self.ESC
                elif b == 0x07:
                    bells += 1
            elif st == self.ESC:
                if b == 0x5D:  # ]
                    self.state = self.OSC
                    self.osc.clear()
                elif b in (0x50, 0x58, 0x5E, 0x5F):  # P X ^ _
                    self.state = self.STRING
                elif b == 0x1B:
                    self.state = self.ESC
                else:
                    self.state = self.NORMAL
            elif st == self.OSC:
                if b == 0x07:
                    title = self._finish_osc() or title
                    self.state = self.NORMAL
                elif b == 0x1B:
                    self.state = self.OSC_ESC
                elif len(self.osc) < OSC_LIMIT:
                    self.osc.append(b)
            elif st == self.OSC_ESC:
                if b == 0x5C:  # ST = ESC \
                    title = self._finish_osc() or title
                    self.state = self.NORMAL
                else:
                    # malformed: treat as a new escape sequence
                    self.osc.clear()
                    self.state = self.OSC if b == 0x5D else self.NORMAL
            elif st == self.STRING:
                if b == 0x1B:
                    self.state = self.STRING_ESC
            elif st == self.STRING_ESC:
                self.state = self.NORMAL if b == 0x5C else self.STRING

        return bells, title

    def _finish_osc(self) -> Optional[str]:
        data = bytes(self.osc)
        self.osc.clear()
        for prefix in (b"0;", b"2;"):
            if data.startswith(prefix):
                return data[len(prefix):].decode("utf-8", errors="replace")
        return None


class Terminal:
    """One terminal session: a pty running either a tmux client or a shell."""

    def __init__(
        self,
        id: str,
        command: List[str],
        env: Dict[str, str],
        cwd: str,
        tmux: Optional[Tmux] = None,
        title: str = "",
        on_bell: Optional[Callable[["Terminal"], Awaitable[None]]] = None,
    ):
        self.id = id
        self.command = command
        self.env = env
        self.cwd = cwd
        self.tmux = tmux
        self.title = title
        self.on_bell = on_bell

        self.rows = 24
        self.cols = 80

        self.process: Optional[asyncio.subprocess.Process] = None
        self.master_fd: Optional[int] = None
        self.client_tty: Optional[str] = None
        self._sockets: Set = set()
        self.completed = False
        self.exitcode: Optional[int] = None

        self._loop = asyncio.get_running_loop()
        self._decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        self._scanner = OutputScanner()
        self._replay = bytearray()
        self._pending_out: List[str] = []
        self._out_event = asyncio.Event()
        self._write_buffer = bytearray()
        self._writer_active = False
        self._closing = False
        self._last_bell = 0.0
        self._tasks: List[asyncio.Task] = []
        self._attach_lock = asyncio.Lock()

        decky.logger.info("[terminal][%s] created (persistent=%s)", self.id, self.persistent)

    @property
    def persistent(self) -> bool:
        return self.tmux is not None

    # LIFECYCLE ============================================
    async def start(self, create_session: bool = True):
        if self.persistent and create_session:
            await self.tmux.new_session(
                self.id, self.command, self.cwd, self.cols, self.rows, self.env
            )

        await self._spawn()
        self._tasks.append(asyncio.ensure_future(self._sender()))

    async def _spawn(self):
        master_fd, slave_fd = pty.openpty()
        self.client_tty = os.ttyname(slave_fd)
        self._set_winsize(master_fd, self.rows, self.cols)

        argv = self.tmux.attach_command(self.id) if self.persistent else self.command

        def preexec():
            os.setsid()
            fcntl.ioctl(0, termios.TIOCSCTTY, 0)

        try:
            self.process = await asyncio.create_subprocess_exec(
                *argv,
                stdin=slave_fd,
                stdout=slave_fd,
                stderr=slave_fd,
                env=self.env,
                cwd=self.cwd,
                preexec_fn=preexec,
                close_fds=True,
            )
        finally:
            os.close(slave_fd)

        os.set_blocking(master_fd, False)
        self.master_fd = master_fd
        self._loop.add_reader(master_fd, self._on_readable)
        self._tasks.append(asyncio.ensure_future(self._wait_process(self.process)))

    async def _reattach(self):
        """Replace our tmux client with a new one; the session is untouched."""
        async with self._attach_lock:
            if self._closing:
                return
            await self._replace_client()

    async def _replace_client(self):
        old = self.process
        # cleared first, so _wait_process ignores the old client's exit
        self.process = None
        # stop forwarding the old client's output; the hangup also ends it
        self._close_pty()
        if old is not None and old.returncode is None:
            try:
                os.killpg(old.pid, signal.SIGHUP)
            except ProcessLookupError:
                pass
        # a partial UTF-8 sequence or escape from the old client must not leak
        self._decoder.reset()
        self._scanner = OutputScanner()
        await self._spawn()

    async def _wait_process(self, process: asyncio.subprocess.Process):
        code = await process.wait()
        if process is not self.process or self._closing:
            return

        self._drain_output()
        self._close_pty()

        if self.persistent and await self.tmux.has_session(self.id):
            # client died but the session is alive: re-attach
            decky.logger.warning("[terminal][%s] tmux client exited (%s), re-attaching", self.id, code)
            await asyncio.sleep(0.5)
            async with self._attach_lock:
                # skipped if a view re-attached in the meantime
                if not self._closing and self.process is process:
                    await self._spawn()
            return

        self.completed = True
        self.exitcode = code
        decky.logger.info("[terminal][%s] exited with %s", self.id, code)
        self._queue_output("\r\n\x1b[2m[process exited]\x1b[0m\r\n")
        await decky.emit("terminal_exit#" + self.id, code)

    async def shutdown(self, kill_session: bool = True):
        self._closing = True

        if self.process is not None and self.process.returncode is None:
            try:
                os.killpg(self.process.pid, signal.SIGHUP)
            except ProcessLookupError:
                pass
            try:
                await asyncio.wait_for(self.process.wait(), 2)
            except asyncio.TimeoutError:
                try:
                    os.killpg(self.process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass

        self._close_pty()

        if self.persistent and kill_session:
            await self.tmux.kill_session(self.id)

        if kill_session:
            for ws in list(self._sockets):
                asyncio.ensure_future(ws.close(code=4404, message=b"terminal closed"))

        for task in self._tasks:
            task.cancel()
        self._tasks.clear()

    def _close_pty(self):
        if self.master_fd is None:
            return
        try:
            self._loop.remove_reader(self.master_fd)
            self._loop.remove_writer(self.master_fd)
        except Exception:
            pass
        try:
            os.close(self.master_fd)
        except OSError:
            pass
        self.master_fd = None
        self._writer_active = False
        self._write_buffer.clear()

    # SIZE =================================================
    @staticmethod
    def _set_winsize(fd: int, rows: int, cols: int):
        fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))

    async def change_window_size(self, rows: int, cols: int):
        rows, cols = max(int(rows), 2), max(int(cols), 2)
        self.rows, self.cols = rows, cols
        if self.master_fd is not None:
            # the kernel delivers SIGWINCH to the pty's foreground process group
            self._set_winsize(self.master_fd, rows, cols)

    # INPUT ================================================
    async def send_input(self, data: str):
        await self.send_bytes(data.encode("utf-8"))

    async def send_bytes(self, data: bytes):
        if self.master_fd is None or not data:
            return
        self._write_buffer += data
        self._flush_input()

    def _flush_input(self):
        if self.master_fd is None:
            return
        while self._write_buffer:
            try:
                written = os.write(self.master_fd, self._write_buffer)
            except BlockingIOError:
                break
            except OSError as e:
                decky.logger.warning("[terminal][%s] write failed: %s", self.id, e)
                self._write_buffer.clear()
                break
            del self._write_buffer[:written]

        if self._write_buffer and not self._writer_active:
            self._loop.add_writer(self.master_fd, self._flush_input)
            self._writer_active = True
        elif not self._write_buffer and self._writer_active:
            self._loop.remove_writer(self.master_fd)
            self._writer_active = False

    # OUTPUT ===============================================
    def _on_readable(self):
        self._drain_output()

    def _drain_output(self):
        if self.master_fd is None:
            return
        budget = READ_BUDGET
        while budget > 0:
            try:
                chunk = os.read(self.master_fd, READ_CHUNK)
            except BlockingIOError:
                break
            except OSError as e:
                if e.errno != errno.EIO:  # EIO = all slave fds closed
                    decky.logger.warning("[terminal][%s] read failed: %s", self.id, e)
                self._loop.remove_reader(self.master_fd)
                break
            if not chunk:
                self._loop.remove_reader(self.master_fd)
                break
            budget -= len(chunk)
            self._handle_output(chunk)

    def _handle_output(self, chunk: bytes):
        bells, title = self._scanner.feed(chunk)
        if title is not None:
            self.title = title
        if bells:
            self._ring_bell()

        if not self.persistent:
            self._replay += chunk
            if len(self._replay) > REPLAY_LIMIT:
                del self._replay[: len(self._replay) - REPLAY_LIMIT]

        text = self._decoder.decode(chunk)
        if text:
            self._queue_output(text)

    def _queue_output(self, text: str):
        if not self._sockets:
            return
        self._pending_out.append(text)
        self._out_event.set()

    async def _sender(self):
        # single sender keeps output ordered and coalesces bursts
        while True:
            await self._out_event.wait()
            self._out_event.clear()
            if not self._pending_out:
                continue
            data = "".join(self._pending_out)
            self._pending_out.clear()
            for ws in list(self._sockets):
                if ws.closed:
                    self._sockets.discard(ws)
                    continue
                try:
                    await ws.send_str(data)
                except Exception as e:
                    decky.logger.warning("[terminal][%s] send failed: %s", self.id, e)
                    self._sockets.discard(ws)

    def _ring_bell(self):
        now = time.monotonic()
        if now - self._last_bell < BELL_THROTTLE_SECONDS or self.on_bell is None:
            return
        self._last_bell = now
        asyncio.ensure_future(self.on_bell(self))

    # CONNECTIONS ==========================================
    # Output only goes to the private WebSocket connections (see io_server.py),
    # never through Decky events, which Decky logs verbatim.
    def attach(self, ws) -> None:
        self._sockets.add(ws)

    def detach(self, ws) -> None:
        self._sockets.discard(ws)
        if not self._sockets:
            self._pending_out.clear()

    @property
    def is_subscribed(self) -> bool:
        return bool(self._sockets)

    def subscribe(self) -> bool:
        # legacy Decky method, output now flows over the I/O server
        return True

    def unsubscribe(self) -> bool:
        return True

    async def send_current_buffer(self):
        if not self._sockets:
            return
        if self.persistent and not self.completed and not self._closing:
            # A view starts as a blank xterm. `refresh-client` would only
            # repaint: tmux sends terminal modes (mouse tracking, bracketed
            # paste, alternate screen) when a client attaches and when they
            # change, so a view opened later never learns them and the mouse
            # wheel stops reaching apps like Claude Code. A fresh client sends
            # the complete setup plus a repaint.
            await self._reattach()
            return
        if self._replay:
            self._queue_output(codecs.decode(bytes(self._replay), "utf-8", errors="replace"))

    # SERIALIZE ============================================
    def serialize(self) -> dict:
        data = dict(
            is_started=self.process is not None,
            is_completed=self.completed,
            persistent=self.persistent,
        )
        if self.process is not None:
            data["pid"] = self.process.pid
        if self.exitcode is not None:
            data["exitcode"] = self.exitcode
        if self.title and self.title.strip():
            data["title"] = self.title
        return data
