"""Pre-warmed PyQt5 daemon with Unix socket IPC for <20ms seamless screen-native DX Ink toggle."""
from __future__ import annotations

import json
import os
from pathlib import Path
import signal
import socket
import threading

from .config import ensure_private_dir, get_state_dir, load_config
from .context_bridge import ContextBridge
from .store import InkStore


def socket_path(state_dir: Path | None = None) -> Path:
    return (state_dir or get_state_dir()) / "daemon.sock"


def pid_path(state_dir: Path | None = None) -> Path:
    return (state_dir or get_state_dir()) / "daemon.pid"


def send_command(command: str, state_dir: Path | None = None, timeout: float = 1.2) -> dict | None:
    sock_file = socket_path(state_dir)
    if not sock_file.is_socket():
        return None
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as cli:
            cli.settimeout(timeout)
            cli.connect(str(sock_file))
            cli.sendall((command.strip() + "\n").encode("utf-8"))
            raw = cli.recv(65536).decode("utf-8", errors="replace").strip()
            return json.loads(raw) if raw else {"ok": True}
    except (OSError, ValueError):
        return None


def is_daemon_running(state_dir: Path | None = None) -> bool:
    resp = send_command("status", state_dir=state_dir, timeout=0.5)
    return bool(resp and resp.get("ok"))


class InkDaemon:
    """Keeps a hidden zero-window ScreenInkOverlay resident for instant Super+Shift+I wakeup."""

    def __init__(self, state_dir: Path | None = None):
        from PyQt5 import QtCore, QtWidgets
        from .overlay import ScreenInkOverlay

        self._QtCore = QtCore
        self._QtWidgets = QtWidgets
        self.state_dir = ensure_private_dir(state_dir or get_state_dir())
        self.cfg = load_config()
        self.store = InkStore(self.state_dir / "ink.db")
        self.bridge = ContextBridge()
        self._sock: socket.socket | None = None
        self._running = False

        self.app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(["dx-ink"])
        self.app.setQuitOnLastWindowClosed(False)
        self.overlay = ScreenInkOverlay(self.store, bridge=self.bridge, cfg=self.cfg, standalone=False)
        self._board = None  # lazy-instantiated only if user explicitly requests `dx i board`

        class _BridgeSignaler(QtCore.QObject):
            commandReceived = QtCore.pyqtSignal(str)

        self._signaler = _BridgeSignaler()
        self._signaler.commandReceived.connect(self._handle_gui_command)

    def _get_board(self):
        if self._board is None:
            from .pad_window import InkPadWindow

            self._board = InkPadWindow(self.store, bridge=self.bridge, cfg=self.cfg, standalone=False)
        return self._board

    def _handle_gui_command(self, raw: str) -> None:
        cmd = raw.strip()
        if cmd == "toggle":
            if self.overlay.isVisible() and not self.overlay._dissolving:
                if self.overlay.strokes:
                    self.overlay.catch_and_dissolve(use_ai=True)
                else:
                    self.overlay.dismiss_immediately()
            else:
                self.overlay.activate_on_active_monitor("direct")
        elif cmd == "show":
            self.overlay.activate_on_active_monitor("direct")
        elif cmd == "hide":
            self.overlay.dismiss_immediately()
        elif cmd in ("direct", "park", "screen", "start", "fidget"):
            self.overlay.activate_on_active_monitor(cmd)
        elif cmd == "board":
            board = self._get_board()
            if board.isVisible():
                board.hide()
            else:
                board.show_and_focus("park")
        elif cmd.startswith("toast:"):
            msg = cmd.split(":", 1)[1].strip()
            if msg:
                self.overlay.toast.popup_message(msg)
        elif cmd.startswith("notify_done:"):
            msg = cmd.split(":", 1)[1].strip() or "后台任务完成，回来继续！"
            self.overlay.notify_wait_complete(msg)
        elif cmd == "quit":
            self._running = False
            self.app.quit()

    def _start_socket_server(self) -> None:
        s_path = socket_path(self.state_dir)
        if s_path.exists():
            try:
                s_path.unlink()
            except OSError:
                pass
        srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        srv.bind(str(s_path))
        try:
            s_path.chmod(0o600)
        except OSError:
            pass
        srv.listen(8)
        srv.settimeout(0.5)
        self._sock = srv

        def _accept_loop() -> None:
            while self._running:
                try:
                    conn, _ = srv.accept()
                except socket.timeout:
                    continue
                except OSError:
                    break
                with conn:
                    try:
                        data = conn.recv(4096).decode("utf-8", errors="replace").strip()
                    except OSError:
                        continue
                    if data == "status":
                        resp = {
                            "ok": True,
                            "pid": os.getpid(),
                            "surface": "overlay",
                            "visible": self.overlay.isVisible(),
                            "mode": self.overlay.mode,
                            "auto_catch_s": self.overlay.auto_catch_s if self.overlay.auto_catch_enabled else 0,
                        }
                    else:
                        self._signaler.commandReceived.emit(data or "toggle")
                        resp = {"ok": True, "command": data or "toggle"}
                    try:
                        conn.sendall((json.dumps(resp, ensure_ascii=False) + "\n").encode("utf-8"))
                    except OSError:
                        pass

        threading.Thread(target=_accept_loop, daemon=True).start()

    def run(self) -> int:
        self._running = True
        pid_path(self.state_dir).write_text(f"{os.getpid()}\n", encoding="utf-8")
        self._start_socket_server()

        def _stop(*_args) -> None:
            self._signaler.commandReceived.emit("quit")

        signal.signal(signal.SIGTERM, _stop)
        signal.signal(signal.SIGINT, _stop)

        pulse = self._QtCore.QTimer()
        pulse.setInterval(250)
        pulse.timeout.connect(lambda: None)
        pulse.start()

        try:
            return int(self.app.exec_())
        finally:
            self._running = False
            if self._sock is not None:
                try:
                    self._sock.close()
                except OSError:
                    pass
            for p in (socket_path(self.state_dir), pid_path(self.state_dir)):
                try:
                    if p.exists():
                        p.unlink()
                except OSError:
                    pass
