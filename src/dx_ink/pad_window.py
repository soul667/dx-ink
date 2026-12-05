"""DX Ink floating Paper/Obsidian ADHD handwriting pad window."""
from __future__ import annotations

from datetime import datetime
from pathlib import Path
import threading
import time
from typing import Any

from PyQt5 import QtCore, QtGui, QtWidgets

from .ai_client import ParseResult, parse_ink_image
from .canvas import InkCanvas, SlashTaskBanner
from .config import get_pages_dir, get_state_dir, load_config, save_config
from .context_bridge import ActiveFocus, ContextBridge
from .kinematics import Stroke, StrokePoint
from .sound import play_sfx
from .store import InkStore
from .tokens import MONO_CSS, SERIF_CSS, Theme, get_theme


def _rel_time(ts: float) -> str:
    delta = max(0.0, time.time() - float(ts or 0))
    if delta < 60:
        return "刚刚"
    if delta < 3600:
        return f"{int(delta // 60)}m前"
    if delta < 86400:
        return f"{int(delta // 3600)}h前"
    return datetime.fromtimestamp(ts).strftime("%m-%d %H:%M")


class _AiCatchWorker(QtCore.QObject):
    finished = QtCore.pyqtSignal(str, object, bool, bool)  # page_id, ParseResult, synced_note, synced_todo

    def __init__(
        self,
        *,
        page_id: str,
        png_path: Path,
        mode: str,
        kinematics_summary: str,
        workspace_root: str,
        workspace_name: str,
        cfg: dict[str, Any],
        store: InkStore,
        bridge: ContextBridge,
    ):
        super().__init__()
        self.page_id = page_id
        self.png_path = png_path
        self.mode = mode
        self.kinematics_summary = kinematics_summary
        self.workspace_root = workspace_root
        self.workspace_name = workspace_name
        self.cfg = cfg
        self.store = store
        self.bridge = bridge

    def run(self) -> None:
        res = parse_ink_image(
            self.png_path,
            mode=self.mode,
            kinematics_summary=self.kinematics_summary,
            workspace_name=self.workspace_name,
            cfg=self.cfg,
        )
        synced_note = False
        synced_todo = False

        if res.ok:
            if self.cfg.get("auto_sync_note", True) and res.transcript:
                summary_line = f"[DX Ink · {self.mode}] {res.transcript}"
                if res.one_tiny_step:
                    summary_line += f" → 2min第一步: {res.one_tiny_step}"
                synced_note = self.bridge.push_note(
                    summary_line,
                    workspace_root=self.workspace_root,
                    image_path=str(self.png_path),
                )
            if self.cfg.get("auto_sync_todo", True):
                for item in res.parked_items:
                    if item.get("kind") == "todo" and item.get("text"):
                        if self.bridge.push_todo(
                            item["text"],
                            detail=f"From DX Ink ({self.page_id})",
                            workspace_root=self.workspace_root,
                        ):
                            synced_todo = True
            self.store.update_page_ai(
                self.page_id,
                transcript=res.transcript,
                mood_state=res.mood_state,
                one_tiny_step=res.one_tiny_step,
                ai_reply=res.reply_one_liner,
                ai_status="done",
                synced_note=synced_note,
                synced_todo=synced_todo,
                parked_items=res.parked_items,
            )
        else:
            self.store.update_page_ai(
                self.page_id,
                transcript="",
                mood_state="calm",
                one_tiny_step="",
                ai_reply=res.reply_one_liner,
                ai_status="offline",
            )
        self.finished.emit(self.page_id, res, synced_note, synced_todo)


class InkPadWindow(QtWidgets.QWidget):
    """Minimalist DX Paper/Obsidian ADHD handwriting pad with single-task slash & blind-box drawer."""

    MODE_LABELS = (
        ("park", "停机坪"),
        ("start", "2分钟破冰"),
        ("fidget", "🌊 解压锚"),
        ("screen", "🔴 屏幕红笔"),
    )

    def __init__(
        self,
        store: InkStore,
        *,
        bridge: ContextBridge | None = None,
        cfg: dict[str, Any] | None = None,
        standalone: bool = True,
        initial_mode: str = "park",
    ):
        super().__init__()
        self.store = store
        self.bridge = bridge or ContextBridge()
        self.cfg = cfg or load_config()
        self.standalone = standalone
        self.theme: Theme = get_theme(str(self.cfg.get("theme", "paper")))
        self.mode = initial_mode if initial_mode in ("park", "start", "fidget", "screen") else "park"

        self._focus = ActiveFocus()
        self._focus_offset = 0
        self._custom_tiny_step = ""
        self._drag_origin: QtCore.QPoint | None = None
        self._workers: list[tuple[QtCore.QThread, _AiCatchWorker]] = []

        self._configure_window()
        self._build_ui()
        self._apply_theme()
        self.refresh_context()
        self.set_mode(self.mode)

    def _configure_window(self) -> None:
        flags = QtCore.Qt.FramelessWindowHint | QtCore.Qt.Window
        if self.cfg.get("always_on_top", True):
            flags |= QtCore.Qt.WindowStaysOnTopHint
        self.setWindowFlags(flags)
        self.setWindowTitle("DX Ink")
        self.resize(int(self.cfg.get("window_width", 980)), int(self.cfg.get("window_height", 640)))
        self.setMinimumSize(720, 460)
        self.setWindowOpacity(float(self.cfg.get("window_opacity", 0.97)))

    def _build_ui(self) -> None:
        root = QtWidgets.QVBoxLayout(self)
        root.setContentsMargins(1, 1, 1, 1)
        root.setSpacing(0)

        self._frame = QtWidgets.QFrame(self)
        self._frame.setObjectName("padFrame")
        frame_layout = QtWidgets.QVBoxLayout(self._frame)
        frame_layout.setContentsMargins(0, 0, 0, 0)
        frame_layout.setSpacing(0)
        root.addWidget(self._frame)

        # 1. Draggable minimalist header
        self._header = QtWidgets.QWidget(self._frame)
        self._header.setFixedHeight(42)
        self._header.setObjectName("padHeader")
        hl = QtWidgets.QHBoxLayout(self._header)
        hl.setContentsMargins(14, 0, 10, 0)
        hl.setSpacing(8)

        self._brand_lbl = QtWidgets.QLabel("✦ DX INK")
        self._brand_lbl.setObjectName("brandLbl")
        self._ws_lbl = QtWidgets.QLabel("Workspace")
        self._ws_lbl.setObjectName("wsLbl")
        self._ws_lbl.setFixedHeight(24)
        self._wins_lbl = QtWidgets.QLabel("★ 0")
        self._wins_lbl.setObjectName("winsLbl")
        self._wins_lbl.setFixedHeight(24)
        self._wins_lbl.setToolTip("今日完成的微胜利次数")

        hl.addWidget(self._brand_lbl)
        hl.addWidget(self._ws_lbl)
        hl.addWidget(self._wins_lbl)
        hl.addStretch(1)

        self._mode_btns: dict[str, QtWidgets.QPushButton] = {}
        for key, label in self.MODE_LABELS:
            btn = QtWidgets.QPushButton(label)
            btn.setCheckable(True)
            btn.setCursor(QtCore.Qt.PointingHandCursor)
            btn.clicked.connect(lambda _chk=False, m=key: self.set_mode(m))
            self._mode_btns[key] = btn
            hl.addWidget(btn)

        self._inbox_btn = QtWidgets.QPushButton("盲盒 0")
        self._inbox_btn.setCheckable(True)
        self._inbox_btn.setCursor(QtCore.Qt.PointingHandCursor)
        self._inbox_btn.clicked.connect(self.toggle_drawer)
        hl.addWidget(self._inbox_btn)

        self._theme_btn = QtWidgets.QPushButton("◐")
        self._theme_btn.setFixedWidth(28)
        self._theme_btn.setToolTip("切换 Paper / Obsidian 主题 (T)")
        self._theme_btn.setCursor(QtCore.Qt.PointingHandCursor)
        self._theme_btn.clicked.connect(self.toggle_theme)
        hl.addWidget(self._theme_btn)

        self._close_btn = QtWidgets.QPushButton("×")
        self._close_btn.setFixedWidth(28)
        self._close_btn.setToolTip("收起画板 (Esc)")
        self._close_btn.setCursor(QtCore.Qt.PointingHandCursor)
        self._close_btn.clicked.connect(self.hide_or_quit)
        hl.addWidget(self._close_btn)
        frame_layout.addWidget(self._header)

        # 2. Single-Task Slash-Through Focus Banner
        self._banner = SlashTaskBanner(self.theme, self._frame)
        self._banner.taskSlashed.connect(self._on_task_slashed)
        self._banner.nextRequested.connect(self._on_next_task)
        frame_layout.addWidget(self._banner)

        # 3. Main Body: Canvas + Collapsible Blind-Box Drawer
        body = QtWidgets.QWidget(self._frame)
        bl = QtWidgets.QHBoxLayout(body)
        bl.setContentsMargins(0, 0, 0, 0)
        bl.setSpacing(0)

        self.canvas = InkCanvas(self.theme, body)
        self.canvas.set_grid_style(str(self.cfg.get("grid", "dot")))
        self.canvas.fidget_fade_s = float(self.cfg.get("fidget_fade_seconds", 4.2))
        self.canvas.strokesChanged.connect(self._on_strokes_changed)
        self.canvas.telemetryChanged.connect(self._on_telemetry)
        self.canvas.catchRequested.connect(self.catch_and_park)
        bl.addWidget(self.canvas, 1)

        # Collapsible blind-box drawer (hidden by default to preserve zero clutter)
        self._drawer = QtWidgets.QFrame(body)
        self._drawer.setFixedWidth(310)
        self._drawer.setObjectName("inboxDrawer")
        self._drawer.setVisible(False)
        dl = QtWidgets.QVBoxLayout(self._drawer)
        dl.setContentsMargins(12, 12, 12, 12)
        dl.setSpacing(8)

        drawer_head = QtWidgets.QHBoxLayout()
        self._drawer_title = QtWidgets.QLabel("📦 休息时拆盲盒")
        self._drawer_title.setObjectName("drawerTitle")
        drawer_head.addWidget(self._drawer_title)
        drawer_head.addStretch(1)
        drift_hint = QtWidgets.QLabel("48h无痛自动沉潜")
        drift_hint.setObjectName("mutedHint")
        drawer_head.addWidget(drift_hint)
        dl.addLayout(drawer_head)

        self._drawer_scroll = QtWidgets.QScrollArea(self._drawer)
        self._drawer_scroll.setWidgetResizable(True)
        self._drawer_scroll.setFrameShape(QtWidgets.QFrame.NoFrame)
        self._drawer_list_host = QtWidgets.QWidget()
        self._drawer_list_layout = QtWidgets.QVBoxLayout(self._drawer_list_host)
        self._drawer_list_layout.setContentsMargins(0, 0, 0, 0)
        self._drawer_list_layout.setSpacing(8)
        self._drawer_list_layout.addStretch(1)
        self._drawer_scroll.setWidget(self._drawer_list_host)
        dl.addWidget(self._drawer_scroll, 1)

        bl.addWidget(self._drawer)
        frame_layout.addWidget(body, 1)

        # 4. Ultra-slim Bottom Bar (2 ink colors only — zero decision fatigue!)
        self._footer = QtWidgets.QWidget(self._frame)
        self._footer.setFixedHeight(46)
        self._footer.setObjectName("padFooter")
        fl = QtWidgets.QHBoxLayout(self._footer)
        fl.setContentsMargins(12, 0, 12, 0)
        fl.setSpacing(6)

        self._ink_btn = QtWidgets.QPushButton("● 墨 [1]")
        self._ink_btn.setCheckable(True)
        self._ink_btn.setChecked(True)
        self._ink_btn.clicked.connect(lambda: self._select_tool("ink"))

        self._red_btn = QtWidgets.QPushButton("● 红 [2]")
        self._red_btn.setObjectName("redBtn")
        self._red_btn.setCheckable(True)
        self._red_btn.clicked.connect(lambda: self._select_tool("redline"))

        self._erase_btn = QtWidgets.QPushButton("擦 [E]")
        self._erase_btn.setCheckable(True)
        self._erase_btn.clicked.connect(lambda: self._select_tool("eraser"))

        self._undo_btn = QtWidgets.QPushButton("撤 [Z]")
        self._undo_btn.clicked.connect(self.canvas.undo)

        self._clear_btn = QtWidgets.QPushButton("清 [C]")
        self._clear_btn.clicked.connect(self.canvas.clear_canvas)

        self._grid_btn = QtWidgets.QPushButton("格 [G]")
        self._grid_btn.clicked.connect(self.cycle_grid)

        for b in (self._ink_btn, self._red_btn, self._erase_btn, self._undo_btn, self._clear_btn, self._grid_btn):
            b.setCursor(QtCore.Qt.PointingHandCursor)
            fl.addWidget(b)

        self._status_lbl = QtWidgets.QLabel("就绪 · 抓笔即写")
        self._status_lbl.setObjectName("statusLbl")
        fl.addSpacing(8)
        fl.addWidget(self._status_lbl, 1)

        self._save_btn = QtWidgets.QPushButton("仅存 [S]")
        self._save_btn.setCursor(QtCore.Qt.PointingHandCursor)
        self._save_btn.clicked.connect(lambda: self.catch_and_park(use_ai=False))
        fl.addWidget(self._save_btn)

        self._catch_btn = QtWidgets.QPushButton("⚡ AI 接住 [Enter]")
        self._catch_btn.setObjectName("catchBtn")
        self._catch_btn.setCursor(QtCore.Qt.PointingHandCursor)
        self._catch_btn.clicked.connect(lambda: self.catch_and_park(use_ai=True))
        fl.addWidget(self._catch_btn)

        frame_layout.addWidget(self._footer)

    def _apply_theme(self) -> None:
        t = self.theme
        self.canvas.set_theme(t)
        self._banner.set_theme(t)
        self.setStyleSheet(
            f"""
            #padFrame {{
                background-color: {t.bg_page};
                border: 1px solid {t.border_strong};
            }}
            #padHeader, #padFooter {{
                background-color: {t.bg_panel};
                border-bottom: 1px solid {t.border_hairline};
            }}
            #padFooter {{
                border-bottom: none;
                border-top: 1px solid {t.border_hairline};
            }}
            #brandLbl {{
                font-family: {MONO_CSS};
                font-size: 11px;
                font-weight: 700;
                letter-spacing: 1px;
                color: {t.text_primary};
            }}
            #wsLbl {{
                font-family: {MONO_CSS};
                font-size: 10.5px;
                color: {t.text_secondary};
                background-color: {t.bg_subtle};
                border: 1px solid {t.border_hairline};
                padding: 2px 7px;
            }}
            #winsLbl {{
                font-family: {MONO_CSS};
                font-size: 10.5px;
                font-weight: 700;
                color: {t.win_sage};
                background-color: {t.win_tint};
                border: 1px solid {t.win_sage};
                padding: 2px 7px;
            }}
            QPushButton {{
                background: transparent;
                color: {t.text_secondary};
                border: 1px solid {t.border_hairline};
                border-radius: 0px;
                padding: 4px 9px;
                font-family: {MONO_CSS};
                font-size: 11px;
            }}
            QPushButton:hover {{
                border-color: {t.accent_brass};
                color: {t.text_primary};
            }}
            QPushButton:checked {{
                background-color: {t.text_primary};
                color: {t.bg_page};
                border-color: {t.text_primary};
                font-weight: 600;
            }}
            #redBtn {{
                color: {t.ink_redline};
            }}
            #redBtn:checked {{
                background-color: {t.ink_redline};
                color: #FFFFFF;
                border-color: {t.ink_redline};
            }}
            #catchBtn {{
                background-color: {t.accent_brass};
                color: #FFFFFF;
                border: 1px solid {t.accent_brass};
                font-weight: 700;
                padding: 5px 13px;
            }}
            #catchBtn:hover {{
                background-color: {t.text_primary};
                border-color: {t.text_primary};
                color: {t.bg_page};
            }}
            #statusLbl {{
                font-family: {SERIF_CSS};
                font-size: 12px;
                color: {t.text_secondary};
            }}
            #inboxDrawer {{
                background-color: {t.bg_panel};
                border-left: 1px solid {t.border_hairline};
            }}
            #drawerTitle {{
                font-family: {MONO_CSS};
                font-size: 11.5px;
                font-weight: 700;
                color: {t.text_primary};
            }}
            #mutedHint {{
                font-family: {MONO_CSS};
                font-size: 9.5px;
                color: {t.text_muted};
            }}
            QFrame#parkCard {{
                background-color: {t.bg_card};
                border: 1px solid {t.border_hairline};
                padding: 8px;
            }}
            """
        )

    def _select_tool(self, tool: str) -> None:
        self._ink_btn.setChecked(tool == "ink")
        self._red_btn.setChecked(tool == "redline")
        self._erase_btn.setChecked(tool == "eraser")
        if tool == "eraser":
            self.canvas.set_eraser(True)
        else:
            self.canvas.set_color_role(tool)

    def set_mode(self, mode: str) -> None:
        self.mode = mode if mode in ("park", "start", "fidget", "screen") else "park"
        for k, btn in self._mode_btns.items():
            btn.setChecked(k == self.mode)
        if self.mode == "screen":
            self._capture_screen_backdrop()
            self._select_tool("redline")
        else:
            self.canvas.set_backdrop(None)
        self.canvas.set_mode(self.mode)
        mode_tips = {
            "park": "停机坪模式 · 乱涂杂念，Enter 交给 AI 接住",
            "start": "2分钟破冰 · 涂出卡点，AI 只给唯一超小第一步",
            "fidget": "🌊 动觉解压锚 · 随意划动不存盘，等待结束自动响铃",
            "screen": "🔴 屏幕红笔 · 圈出不懂的地方，Enter 一句话讲透",
        }
        self._status_lbl.setText(mode_tips[self.mode])

    def _capture_screen_backdrop(self) -> None:
        was_visible = self.isVisible()
        if was_visible:
            self.hide()
            QtWidgets.QApplication.processEvents()
            time.sleep(0.08)
        screen = QtWidgets.QApplication.primaryScreen()
        if screen is not None:
            pm = screen.grabWindow(0)
            self.canvas.set_backdrop(pm)
        if was_visible:
            self.show()
            self.raise_()
            self.activateWindow()

    def toggle_theme(self) -> None:
        new_name = "obsidian" if self.theme.name == "paper" else "paper"
        self.theme = get_theme(new_name)
        self.cfg["theme"] = new_name
        save_config(self.cfg)
        self._apply_theme()

    def cycle_grid(self) -> None:
        order = ("dot", "lined", "blank")
        cur = self.canvas.grid_style
        nxt = order[(order.index(cur) + 1) % len(order)] if cur in order else "dot"
        self.canvas.set_grid_style(nxt)
        self.cfg["grid"] = nxt
        save_config(self.cfg)

    def toggle_drawer(self) -> None:
        visible = not self._drawer.isVisible()
        self._drawer.setVisible(visible)
        self._inbox_btn.setChecked(visible)
        if visible:
            self.refresh_drawer()

    def refresh_context(self) -> None:
        self.store.drift_old_items(float(self.cfg.get("drift_hours", 48)))
        self._focus = self.bridge.pick_single_task(offset=self._focus_offset)
        ws_label = self._focus.workspace_name or "Workspace"
        if self._focus.git_branch:
            ws_label = f"{ws_label} · {self._focus.git_branch}"
        self._ws_lbl.setText(ws_label)

        if self._custom_tiny_step:
            self._banner.set_task(self._custom_tiny_step, badge="2MIN", has_real_task=True)
        elif self._focus.todo_title:
            self._banner.set_task(self._focus.todo_title, badge="唯一焦点", has_real_task=True)
        else:
            self._banner.set_task("暂无焦点任务 — 在下方随手写下第一件 2 分钟小事", badge="空白起步", has_real_task=False)

        st = self.store.stats()
        self._wins_lbl.setText(f"★ {st['wins_today']}")
        self._inbox_btn.setText(f"盲盒 {st['inbox_count']}")
        if self._drawer.isVisible():
            self.refresh_drawer()

    def refresh_drawer(self) -> None:
        while self._drawer_list_layout.count() > 1:
            item = self._drawer_list_layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()

        items = self.store.list_parked(include_all=False, limit=25)
        if not items:
            empty = QtWidgets.QLabel("盲盒空空如也。\n\n工作中突然冒出的杂念和想查的问题，都在画板上随手一涂交给 AI，休息时再来拆。")
            empty.setWordWrap(True)
            empty.setObjectName("mutedHint")
            self._drawer_list_layout.insertWidget(0, empty)
            return

        kind_icon = {"todo": "📌", "note": "📝", "lookup": "🔎"}
        for idx, it in enumerate(items):
            card = QtWidgets.QFrame(self._drawer_list_host)
            card.setObjectName("parkCard")
            cl = QtWidgets.QVBoxLayout(card)
            cl.setContentsMargins(8, 7, 8, 7)
            cl.setSpacing(4)

            top = QtWidgets.QHBoxLayout()
            k = str(it.get("kind", "note"))
            meta = QtWidgets.QLabel(f"{kind_icon.get(k, '•')} {k.upper()} · {_rel_time(it.get('created_at', 0))}")
            meta.setObjectName("mutedHint")
            top.addWidget(meta)
            top.addStretch(1)

            focus_btn = QtWidgets.QPushButton("🎯")
            focus_btn.setFixedSize(24, 22)
            focus_btn.setToolTip("设为顶部唯一焦点任务")
            focus_btn.clicked.connect(lambda _c=False, txt=str(it["text"]): self._pin_tiny_step(txt))

            done_btn = QtWidgets.QPushButton("✓")
            done_btn.setFixedSize(24, 22)
            done_btn.setToolTip("完成并记一分微胜利")
            done_btn.clicked.connect(lambda _c=False, row=it: self._complete_parked_item(row))

            top.addWidget(focus_btn)
            top.addWidget(done_btn)
            cl.addLayout(top)

            txt = QtWidgets.QLabel(str(it.get("text", "")))
            txt.setWordWrap(True)
            txt.setStyleSheet(f"color: {self.theme.text_primary}; font-size: 12px;")
            cl.addWidget(txt)

            ans = str(it.get("answer", "")).strip()
            if ans:
                ans_lbl = QtWidgets.QLabel(f"↳ {ans}")
                ans_lbl.setWordWrap(True)
                ans_lbl.setStyleSheet(f"color: {self.theme.text_secondary}; font-size: 11px;")
                cl.addWidget(ans_lbl)

            self._drawer_list_layout.insertWidget(idx, card)

    def _pin_tiny_step(self, text: str) -> None:
        self._custom_tiny_step = text.strip()
        self.refresh_context()
        self._status_lbl.setText(f"🎯 已锁定唯一微任务：{self._custom_tiny_step[:36]}")

    def _complete_parked_item(self, row: dict[str, Any]) -> None:
        self.store.set_parked_state(str(row["id"]), "done")
        self.store.record_win(
            str(row.get("text", "")),
            source="inbox",
            workspace_name=str(row.get("workspace_name", "")),
        )
        play_sfx("slash", enabled=bool(self.cfg.get("sound_enabled", True)))
        self.refresh_context()

    def _on_task_slashed(self, peak_pressure: float) -> None:
        play_sfx("slash", enabled=bool(self.cfg.get("sound_enabled", True)))
        title = self._custom_tiny_step or self._focus.todo_title
        todo_id = "" if self._custom_tiny_step else self._focus.todo_id
        self.store.record_win(
            title,
            source="slash",
            todo_id=todo_id,
            workspace_name=self._focus.workspace_name,
            pressure_peak=peak_pressure,
        )
        if todo_id:
            threading.Thread(target=self.bridge.complete_todo, args=(todo_id,), daemon=True).start()
        self._custom_tiny_step = ""
        self._focus_offset += 1
        self._status_lbl.setText(f"⚔ 暴划达成！已记入今日微胜利：{title[:30]}")
        QtCore.QTimer.singleShot(700, self.refresh_context)

    def _on_next_task(self) -> None:
        self._custom_tiny_step = ""
        self._focus_offset += 1
        self.refresh_context()

    def _on_strokes_changed(self, count: int) -> None:
        if count == 0:
            self._status_lbl.setText("画布已清空 · 抓笔即写")

    def _on_telemetry(self, dev: str, pressure: float, mood: str) -> None:
        mood_zh = {"calm": "平稳", "spark": "灵感涌动", "scattered": "思绪跳脱", "overwhelmed": "过载泄洪"}.get(mood, "")
        extra = f" · {mood_zh}" if mood_zh else ""
        self._status_lbl.setText(f"{dev} · 压感 {pressure:.2f}{extra} · Enter AI接住")

    def catch_and_park(self, *, use_ai: bool = True) -> None:
        if self.mode == "fidget":
            self.canvas.clear_canvas()
            return
        if not self.canvas.has_ink():
            self._status_lbl.setText("画布还是空的，先随手划两笔吧")
            return

        kin = self.canvas.kinematics()
        ts_tag = datetime.now().strftime("%Y%m%d-%H%M%S")
        png_path = get_pages_dir() / f"ink-{ts_tag}.png"
        self.canvas.export_png(png_path)
        strokes_data = [s.to_dict() for s in self.canvas.strokes]

        page = self.store.create_page(
            mode=self.mode,
            workspace_root=self._focus.workspace_root,
            workspace_name=self._focus.workspace_name,
            png_path=str(png_path),
            strokes_data=strokes_data,
            kinematics=kin.to_dict(),
            mood_state=kin.suggested_mood,
            ai_status="pending" if use_ai else "saved_only",
        )
        play_sfx("catch", enabled=bool(self.cfg.get("sound_enabled", True)))
        self.canvas.clear_canvas()

        if not use_ai or not self.cfg.get("ai_enabled", True):
            self._status_lbl.setText(f"✓ 笔迹已存盘 ({page['id']})")
            self.refresh_context()
            return

        self._status_lbl.setText(f"⚡ 已接住 ({page['id']})，AI 正在后台静默整理…")
        thread = QtCore.QThread(self)
        worker = _AiCatchWorker(
            page_id=str(page["id"]),
            png_path=png_path,
            mode=self.mode,
            kinematics_summary=kin.to_prompt_summary(),
            workspace_root=self._focus.workspace_root,
            workspace_name=self._focus.workspace_name,
            cfg=dict(self.cfg),
            store=self.store,
            bridge=self.bridge,
        )
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.finished.connect(self._on_ai_finished)
        worker.finished.connect(thread.quit)
        self._workers.append((thread, worker))
        thread.start()

    def _on_ai_finished(self, page_id: str, res: ParseResult, synced_note: bool, synced_todo: bool) -> None:
        if res.ok and res.one_tiny_step:
            self._custom_tiny_step = res.one_tiny_step
        sync_badges = []
        if synced_note:
            sync_badges.append("Note")
        if synced_todo:
            sync_badges.append("Todo")
        suffix = f" [→{'+'.join(sync_badges)}]" if sync_badges else ""
        self._status_lbl.setText(f"✦ {res.reply_one_liner}{suffix}")
        self.refresh_context()
        self._workers = [(th, wk) for th, wk in self._workers if th.isRunning()]

    def notify_wait_complete(self, message: str = "后台任务跑完了，回来继续！") -> None:
        play_sfx("ready", enabled=bool(self.cfg.get("sound_enabled", True)))
        self._status_lbl.setText(f"🔔 {message}")
        self.show_and_focus()

    def show_and_focus(self, mode: str | None = None) -> None:
        if mode:
            self.set_mode(mode)
        self.refresh_context()
        self.show()
        self.raise_()
        self.activateWindow()

    def hide_or_quit(self) -> None:
        if self.standalone:
            self.close()
        else:
            self.hide()

    def keyPressEvent(self, event: QtGui.QKeyEvent) -> None:
        key = event.key()
        mods = event.modifiers()
        if key == QtCore.Qt.Key_Escape:
            self.hide_or_quit()
            return
        if key in (QtCore.Qt.Key_Return, QtCore.Qt.Key_Enter):
            self.catch_and_park(use_ai=True)
            return
        if key == QtCore.Qt.Key_1:
            self._select_tool("ink")
            return
        if key == QtCore.Qt.Key_2:
            self._select_tool("redline")
            return
        if key == QtCore.Qt.Key_E:
            self._select_tool("eraser")
            return
        if key == QtCore.Qt.Key_Z:
            self.canvas.undo()
            return
        if key == QtCore.Qt.Key_C and not (mods & QtCore.Qt.ControlModifier):
            self.canvas.clear_canvas()
            return
        if key == QtCore.Qt.Key_G:
            self.cycle_grid()
            return
        if key == QtCore.Qt.Key_T:
            self.toggle_theme()
            return
        if key == QtCore.Qt.Key_F:
            self.set_mode("park" if self.mode == "fidget" else "fidget")
            return
        if key == QtCore.Qt.Key_S:
            self.catch_and_park(use_ai=False)
            return
        if key == QtCore.Qt.Key_B:
            self.toggle_drawer()
            return
        super().keyPressEvent(event)

    def mousePressEvent(self, event: QtGui.QMouseEvent) -> None:
        if event.button() == QtCore.Qt.LeftButton and event.pos().y() <= self._header.height():
            self._drag_origin = event.globalPos() - self.frameGeometry().topLeft()
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QtGui.QMouseEvent) -> None:
        if self._drag_origin is not None and (event.buttons() & QtCore.Qt.LeftButton):
            self.move(event.globalPos() - self._drag_origin)
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QtGui.QMouseEvent) -> None:
        self._drag_origin = None
        super().mouseReleaseEvent(event)

    def render_preview(self, out_path: str | Path, *, sample_ink: bool = True, demo: bool = False) -> Path:
        """Render a clean preview PNG of the pad UI (works headlessly under QT_QPA_PLATFORM=offscreen)."""
        if demo:
            self._ws_lbl.setText("dx-ink · main")
            self._wins_lbl.setText("★ 4")
            self._inbox_btn.setText("盲盒 2")
            self._banner.set_task("只打开 canvas.py 验证压感曲线（2 分钟起步）", badge="2MIN", has_real_task=True)
            self._status_lbl.setText("Pen · 压感 0.76 · 灵感涌动 · Enter AI接住")
        if sample_ink and not self.canvas.has_ink():
            # Clean handwritten-style box + flow arrow + checkmark doodle for preview
            box = Stroke(
                points=[
                    StrokePoint(126, 148, 0.55, t=0.0),
                    StrokePoint(278, 145, 0.68, t=0.12),
                    StrokePoint(282, 224, 0.72, t=0.25),
                    StrokePoint(124, 227, 0.64, t=0.38),
                    StrokePoint(126, 148, 0.52, t=0.48),
                ],
                color_role="ink",
                base_width=3.2,
            )
            line1 = Stroke(
                points=[StrokePoint(150 + i * 7, 178 + (i % 3) * 2.5, 0.50 + 0.2 * (i % 2), t=0.6 + i * 0.02) for i in range(16)],
                color_role="ink",
                base_width=2.9,
            )
            line2 = Stroke(
                points=[StrokePoint(152 + i * 6.5, 202 + ((i + 1) % 3) * 2.2, 0.55, t=1.0 + i * 0.02) for i in range(14)],
                color_role="ink",
                base_width=2.9,
            )
            arrow = Stroke(
                points=[
                    StrokePoint(304, 186, 0.65, t=1.4),
                    StrokePoint(368, 182, 0.78, t=1.5),
                    StrokePoint(426, 188, 0.86, t=1.6),
                    StrokePoint(406, 172, 0.74, t=1.66),
                    StrokePoint(426, 188, 0.84, t=1.72),
                    StrokePoint(404, 202, 0.70, t=1.78),
                ],
                color_role="redline",
                base_width=3.6,
            )
            circle = Stroke(
                points=[
                    StrokePoint(
                        532 + 72 * __import__("math").cos(a),
                        188 + 42 * __import__("math").sin(a),
                        0.62 + 0.2 * __import__("math").sin(a * 2),
                        t=2.0 + idx * 0.02,
                    )
                    for idx, a in enumerate([i * 0.24 for i in range(28)])
                ],
                color_role="ink",
                base_width=3.1,
            )
            check = Stroke(
                points=[
                    StrokePoint(504, 188, 0.60, t=2.7),
                    StrokePoint(524, 208, 0.88, t=2.8),
                    StrokePoint(566, 166, 0.76, t=2.92),
                ],
                color_role="redline",
                base_width=3.8,
            )
            self.canvas.load_strokes([box, line1, line2, arrow, circle, check])
        self.show()
        QtWidgets.QApplication.processEvents()
        target = Path(out_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        pm = self.grab()
        pm.save(str(target), "PNG")
        return target
