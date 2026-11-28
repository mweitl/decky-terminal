import json
import os
import platform
import uuid
from typing import Any, Dict, List, Optional

import decky

from . import environment
from .common import Common
from .io_server import IOServer
from .nato import phoneticize
from .terminal import Terminal
from .tmux import Tmux

LOGIN_SHELLS = {"sh", "bash", "zsh", "fish", "dash", "ksh", "mksh"}


class DeckyTerminal:
    def __init__(self) -> None:
        self._terminal_sessions: Dict[str, Terminal] = dict()
        self.tmux: Optional[Tmux] = None
        self.io_server: Optional[IOServer] = None

    # LIFECYCLE =============================================
    async def setup(self):
        self.io_server = IOServer(self.get_terminal)
        await self.io_server.start()

        config = await self.get_config()
        if config.get("persistent_sessions", True):
            self.tmux = Tmux.detect(decky.DECKY_PLUGIN_RUNTIME_DIR)
            if self.tmux is None:
                decky.logger.warning("tmux not found, sessions will not survive plugin restarts")
            else:
                self.tmux.write_config()
                await self.restore_sessions()

    async def restore_sessions(self):
        if self.tmux is None:
            return
        for session in await self.tmux.list_sessions():
            terminal_id = session["id"]
            if terminal_id in self._terminal_sessions:
                continue
            terminal = await self._make_terminal(terminal_id, [], session.get("title") or "")
            try:
                await terminal.start(create_session=False)
                self._terminal_sessions[terminal_id] = terminal
                decky.logger.info("restored tmux session %s", terminal_id)
            except Exception as e:
                decky.logger.exception("failed to restore session %s: %s", terminal_id, e)

    async def unload(self):
        # detach only: persistent sessions keep running
        for terminal in list(self._terminal_sessions.values()):
            await terminal.shutdown(kill_session=False)
        self._terminal_sessions = dict()
        if self.io_server is not None:
            await self.io_server.stop()
            self.io_server = None

    def get_io_endpoint(self) -> Optional[dict]:
        return self.io_server.endpoint() if self.io_server is not None else None

    async def uninstall(self, cleanup_delay: float = 60):
        # Decky calls this before every update too: keep the sessions and let
        # a detached watchdog end them only if the plugin is really removed.
        if self.tmux is None:
            for terminal in list(self._terminal_sessions.values()):
                await terminal.shutdown(kill_session=True)
            self._terminal_sessions = dict()
            if self.io_server is not None:
                await self.io_server.stop()
                self.io_server = None
            return

        await self.unload()
        self.tmux.schedule_cleanup_if_removed(decky.DECKY_PLUGIN_DIR, cleanup_delay)

    def is_running(self):
        # Deprecated
        return True

    # GET_SHELL =============================================
    async def get_shells(self) -> List[str]:
        if platform.system() == "Windows":
            return ["powershell", "cmd"]

        data = await Common.read_file("/etc/shells")
        if data is not None:
            shells = [line.strip() for line in data.splitlines()]
            shells = [s for s in shells if s.startswith("/") and os.access(s, os.X_OK)]
            if shells:
                return list(dict.fromkeys(shells))

        return ["/bin/sh"]

    # CONFIG ================================================
    def get_config_filename(self) -> str:
        return os.path.join(decky.DECKY_PLUGIN_SETTINGS_DIR, "config.json")

    async def get_config(self) -> dict:
        config = await self._get_config()
        if config is None:
            config = dict(__version__=1)
            await self._write_config(config)
        return config

    async def append_config(self, new_config: Dict[str, Any]) -> bool:
        prev_config = await self._get_config()
        if prev_config is None:
            prev_config = dict(__version__=1)

        config = Common.merge_dict(prev_config, new_config)
        return await self._write_config(config)

    async def get_default_shell(self) -> str:
        config = await self.get_config()
        shell = config.get("default_shell")
        if shell and os.access(shell, os.X_OK):
            return shell

        # the user's login shell (bash on SteamOS) reads ~/.bashrc, unlike /bin/sh
        login = environment.login_shell()
        if login:
            return login

        shells = await self.get_shells()
        return "/bin/bash" if "/bin/bash" in shells else shells[0]

    async def set_default_shell(self, shell: str) -> bool:
        return await self.append_config(dict(default_shell=shell))

    # SUBSCRIPTION ============================================
    async def subscribe(self, terminal_id: str) -> bool:
        term = self.get_terminal(terminal_id)
        if term is not None:
            return term.subscribe()
        return False

    async def unsubscribe(self, terminal_id: str) -> bool:
        term = self.get_terminal(terminal_id)
        if term is not None:
            return term.unsubscribe()
        return True

    # CONFIG - INTERNAL =======================================
    async def _get_config(self) -> Optional[dict]:
        try:
            data = await Common.read_file(self.get_config_filename())
            if data is None:
                raise IOError()
            return json.loads(data)
        except (IOError, ValueError):
            return None

    async def _write_config(self, config: dict) -> bool:
        return await Common.write_file(self.get_config_filename(), json.dumps(config))

    async def _use_display(self) -> bool:
        config = await self._get_config() or {}
        return config.get("use_display") is True

    # TERMINAL CREATION =====================================
    @staticmethod
    def _shell_command(shell: str) -> List[str]:
        if os.path.basename(shell) in LOGIN_SHELLS:
            return [shell, "-l"]
        return [shell]

    async def _make_terminal(self, terminal_id: str, command: List[str], title: str) -> Terminal:
        return Terminal(
            terminal_id,
            command,
            env=environment.terminal_env(use_display=await self._use_display()),
            cwd=environment.home_dir(),
            tmux=self.tmux,
            title=title or phoneticize(terminal_id[0:4]),
            on_bell=self._on_bell,
        )

    async def create_terminal(self, terminal_id: str = None, cmdline: Optional[str] = None):
        if cmdline is None:
            cmdline = await self.get_default_shell()

        if terminal_id is None:
            terminal_id = str(uuid.uuid4())

        if self._terminal_sessions.get(terminal_id) is None:
            terminal = await self._make_terminal(terminal_id, self._shell_command(cmdline), "")
            await terminal.start()
            self._terminal_sessions[terminal_id] = terminal

        return terminal_id

    async def remove_terminal(self, terminal_id: str):
        terminal = self._terminal_sessions.pop(terminal_id, None)
        if terminal is not None:
            await terminal.shutdown(kill_session=True)

    def get_terminal(self, terminal_id) -> Optional[Terminal]:
        return self._terminal_sessions.get(terminal_id)

    def get_terminal_ids(self) -> List[str]:
        return list(self._terminal_sessions.keys())

    def set_terminal_title(self, terminal_id, title):
        term = self.get_terminal(terminal_id)
        if term is not None:
            term.title = title

    def get_terminals(self) -> Dict[str, Terminal]:
        return self._terminal_sessions

    # NOTIFICATIONS =========================================
    async def _on_bell(self, terminal: Terminal):
        # only the id: Decky logs event arguments, titles can describe your work
        await decky.emit("terminal_bell", terminal.id)
