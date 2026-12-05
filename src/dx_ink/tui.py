"""Textual TUI for DX Ink: browse blind-box parked thoughts, handwritten pages, and dopamine wins."""
from __future__ import annotations

from datetime import datetime
import subprocess
import sys

from textual.app import App, ComposeResult
from textual.containers import Horizontal, Vertical
from textual.widgets import DataTable, Footer, Header, Static

from .config import get_state_dir, load_config
from .sound import play_sfx
from .store import InkStore


def _fmt_ts(ts: float) -> str:
    return datetime.fromtimestamp(ts).strftime("%m-%d %H:%M")


class InkTUI(App):
    TITLE = "DX Ink · ADHD 盲盒与手写档案"
    BINDINGS = [
        ("q", "quit", "退出"),
        ("r", "refresh_data", "刷新"),
        ("d", "complete_selected", "完成盲盒条目"),
        ("p", "open_pad", "打开手写板"),
    ]
    CSS = """
    Screen { background: #121211; color: #ECEAE4; }
    #summary { height: 3; padding: 0 2; content-align: left middle; background: #1A1A18; color: #C2A36B; border-bottom: solid #2C2B27; }
    #main { height: 1fr; }
    .pane { width: 1fr; border-right: solid #2C2B27; padding: 0 1; }
    .pane_title { height: 2; color: #A6A39B; text-style: bold; content-align: left middle; }
    DataTable { height: 1fr; background: #121211; }
    """

    def __init__(self):
        super().__init__()
        self.store = InkStore(get_state_dir() / "ink.db")
        self.cfg = load_config()
        self._parked_ids: list[str] = []

    def compose(self) -> ComposeResult:
        yield Header(show_clock=True)
        yield Static("", id="summary")
        with Horizontal(id="main"):
            with Vertical(classes="pane"):
                yield Static("📦 停机坪盲盒（按 d 标记完成并记微胜利）", classes="pane_title")
                yield DataTable(id="inbox_tbl", cursor_type="row")
            with Vertical(classes="pane"):
                yield Static("✍️ 手写页档案与 AI 转写", classes="pane_title")
                yield DataTable(id="pages_tbl", cursor_type="row")
        yield Footer()

    def on_mount(self) -> None:
        inbox = self.query_one("#inbox_tbl", DataTable)
        inbox.add_columns("ID", "类型", "内容 / AI预答")
        pages = self.query_one("#pages_tbl", DataTable)
        pages.add_columns("时间", "模式", "转写 / 2分钟第一步")
        self.action_refresh_data()

    def action_refresh_data(self) -> None:
        self.store.drift_old_items(float(self.cfg.get("drift_hours", 48)))
        st = self.store.stats()
        self.query_one("#summary", Static).update(
            f"✦ 盲盒待拆: {st['inbox_count']}   ·   ★ 今日微胜利: {st['wins_today']}   ·   "
            f"✍️ 手写页: {st['pages_total']}   ·   🌊 已自动沉潜: {st['drifted_count']}"
        )

        inbox = self.query_one("#inbox_tbl", DataTable)
        inbox.clear()
        self._parked_ids.clear()
        for it in self.store.list_parked(include_all=False, limit=40):
            self._parked_ids.append(str(it["id"]))
            label = str(it["text"])
            if it.get("answer"):
                label += f"  ↳ {it['answer']}"
            inbox.add_row(it["id"], it["kind"], label[:80])

        pages = self.query_one("#pages_tbl", DataTable)
        pages.clear()
        for pg in self.store.list_pages(limit=40):
            txt = pg.get("one_tiny_step") or pg.get("transcript") or pg.get("ai_reply") or "(手写页)"
            pages.add_row(_fmt_ts(pg["created_at"]), pg["mode"], txt[:72])

    def action_complete_selected(self) -> None:
        inbox = self.query_one("#inbox_tbl", DataTable)
        row_idx = inbox.cursor_row
        if 0 <= row_idx < len(self._parked_ids):
            pid = self._parked_ids[row_idx]
            updated = self.store.set_parked_state(pid, "done")
            if updated:
                self.store.record_win(updated["text"], source="tui", workspace_name=updated.get("workspace_name", ""))
                play_sfx("slash", enabled=bool(self.cfg.get("sound_enabled", True)))
            self.action_refresh_data()

    def action_open_pad(self) -> None:
        subprocess.Popen([sys.executable, "-m", "dx_ink.cli", "toggle"], start_new_session=True)
