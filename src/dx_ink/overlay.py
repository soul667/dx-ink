"""Zero-window screen-native transparent ink overlay with 1.5s auto-catch & XShape click-through."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
import math
import os
from pathlib import Path
import random
import threading
import time
from typing import Any

from PyQt5 import QtCore, QtGui, QtWidgets

from .ai_client import ParseResult, parse_ink_image
from .config import get_pages_dir, load_config, save_config
from .context_bridge import ActiveFocus, ContextBridge
from .kinematics import Stroke, StrokePoint, analyze_strokes, detect_slash_gesture
from .sound import play_sfx
from .store import InkStore


@dataclass
class _TrailStroke:
    points: list[StrokePoint] = field(default_factory=list)
    created_at: float = 0.0


@dataclass
class _Ripple:
    x: float
    y: float
    created_at: float
    max_radius: float = 44.0


def set_x11_click_through(widget: QtWidgets.QWidget, enabled: bool) -> bool:
    """Toggle X11 XShape empty input region so clicks pass straight through with zero flicker."""
    if os.environ.get("QT_QPA_PLATFORM") == "offscreen" or not os.environ.get("DISPLAY"):
        return False
    try:
        from Xlib import display as xdisplay
        from Xlib.ext import shape

        wid = int(widget.winId())
        dpy = xdisplay.Display()
        try:
            win = dpy.create_resource_object("window", wid)
            if enabled:
                win.shape_rectangles(shape.SO.Set, shape.SK.Input, 0, 0, 0, [])
            else:
                w = max(1, widget.width())
                h = max(1, widget.height())
                win.shape_rectangles(shape.SO.Set, shape.SK.Input, 0, 0, 0, [(0, 0, w, h)])
            dpy.sync()
            return True
        finally:
            dpy.close()
    except Exception:
        return False


def compute_crop_rect(
    strokes: list[Stroke],
    screen_w: int,
    screen_h: int,
    *,
    pad_x: int = 160,
    pad_y: int = 120,
    min_w: int = 480,
    min_h: int = 300,
) -> tuple[int, int, int, int]:
    """Compute context-padded bounding box (x, y, w, h) around user strokes clamped to screen."""
    xs = [p.x for s in strokes for p in s.points]
    ys = [p.y for s in strokes for p in s.points]
    if not xs or not ys:
        return (0, 0, max(1, screen_w), max(1, screen_h))

    x0 = int(min(xs)) - pad_x
    y0 = int(min(ys)) - pad_y
    x1 = int(max(xs)) + pad_x
    y1 = int(max(ys)) + pad_y

    if (x1 - x0) < min_w:
        extra = (min_w - (x1 - x0)) // 2
        x0 -= extra
        x1 += extra
    if (y1 - y0) < min_h:
        extra = (min_h - (y1 - y0)) // 2
        y0 -= extra
        y1 += extra

    x0 = max(0, min(x0, max(0, screen_w - 64)))
    y0 = max(0, min(y0, max(0, screen_h - 64)))
    x1 = min(screen_w, max(x0 + 64, x1))
    y1 = min(screen_h, max(y0 + 64, y1))
    return (x0, y0, x1 - x0, y1 - y0)


def _draw_haloed_stroke(
    painter: QtGui.QPainter,
    stroke: Stroke,
    *,
    alpha_scale: float = 1.0,
    offset_x: float = 0.0,
    offset_y: float = 0.0,
    glow_color: QtGui.QColor | None = None,
) -> None:
    """Render contrast-haloed pressure ink legible over ANY dark or light desktop window."""
    pts = stroke.points
    if not pts or alpha_scale <= 0.01:
        return

    painter.setRenderHint(QtGui.QPainter.Antialiasing, True)
    a_core = int(max(0, min(255, round(242 * alpha_scale))))
    a_halo = int(max(0, min(255, round(135 * alpha_scale))))

    if glow_color is not None:
        core = QtGui.QColor(glow_color)
        core.setAlpha(a_core)
        halo = QtGui.QColor(18, 18, 17, int(a_halo * 0.7))
    elif stroke.color_role == "redline":
        core = QtGui.QColor(228, 72, 62, a_core)       # Crisp editorial vermilion red
        halo = QtGui.QColor(250, 249, 245, a_halo)     # Subtle warm paper halo (pops on dark IDEs!)
    else:
        core = QtGui.QColor(246, 238, 220, a_core)     # Luminous warm ivory/gold ink
        halo = QtGui.QColor(18, 18, 17, int(min(220, a_halo * 1.45)))  # Deep obsidian halo (pops on white PDFs!)

    if len(pts) == 1:
        p = pts[0]
        r = max(1.4, stroke.base_width * (0.42 + 0.9 * (p.pressure ** 0.85)) * 0.5)
        center = QtCore.QPointF(p.x - offset_x, p.y - offset_y)
        painter.setPen(QtCore.Qt.NoPen)
        painter.setBrush(halo)
        painter.drawEllipse(center, r + 1.8, r + 1.8)
        painter.setBrush(core)
        painter.drawEllipse(center, r, r)
        return

    painter.setBrush(QtCore.Qt.NoBrush)
    for is_halo in (True, False):
        col = halo if is_halo else core
        w_pad = 3.4 if is_halo else 0.0
        prev_mid = QtCore.QPointF(pts[0].x - offset_x, pts[0].y - offset_y)
        for i in range(1, len(pts)):
            p0 = pts[i - 1]
            p1 = pts[i]
            mid = QtCore.QPointF((p0.x + p1.x) * 0.5 - offset_x, (p0.y + p1.y) * 0.5 - offset_y)
            pressure = max(0.08, min(1.0, (p0.pressure + p1.pressure) * 0.5))
            tilt_boost = 1.0 + min(0.32, (abs(p1.tilt_x) + abs(p1.tilt_y)) / 180.0)
            w = max(1.2, stroke.base_width * (0.34 + 1.18 * (pressure ** 0.85)) * tilt_boost) + w_pad

            path = QtGui.QPainterPath(prev_mid)
            path.quadTo(QtCore.QPointF(p0.x - offset_x, p0.y - offset_y), mid)
            painter.setPen(QtGui.QPen(col, w, QtCore.Qt.SolidLine, QtCore.Qt.RoundCap, QtCore.Qt.RoundJoin))
            painter.drawPath(path)
            prev_mid = mid

        last = pts[-1]
        w_last = max(1.2, stroke.base_width * (0.34 + 1.18 * (max(0.08, last.pressure) ** 0.85))) + w_pad
        painter.setPen(QtGui.QPen(col, w_last, QtCore.Qt.SolidLine, QtCore.Qt.RoundCap, QtCore.Qt.RoundJoin))
        painter.drawLine(prev_mid, QtCore.QPointF(last.x - offset_x, last.y - offset_y))


class AmbientToastPill(QtWidgets.QWidget):
    """Click-through, focus-free floating micro-toast showing AI's 1-line reply after ink dissolves."""

    def __init__(self, parent: QtWidgets.QWidget | None = None):
        super().__init__(parent)
        flags = (
            QtCore.Qt.FramelessWindowHint
            | QtCore.Qt.WindowStaysOnTopHint
            | QtCore.Qt.Tool
            | QtCore.Qt.WindowTransparentForInput
            | QtCore.Qt.WindowDoesNotAcceptFocus
        )
        self.setWindowFlags(flags)
        self.setAttribute(QtCore.Qt.WA_TranslucentBackground, True)
        self.setAttribute(QtCore.Qt.WA_ShowWithoutActivating, True)
        self.setFocusPolicy(QtCore.Qt.NoFocus)

        self._text = ""
        self._accent = QtGui.QColor(194, 163, 107)
        self._alpha = 0.0
        self._shown_at = 0.0
        self._hold_s = 4.4

        self._timer = QtCore.QTimer(self)
        self._timer.setInterval(20)
        self._timer.timeout.connect(self._tick)

    def popup_message(
        self,
        text: str,
        *,
        screen_geo: QtCore.QRect | None = None,
        accent_hex: str = "#C2A36B",
        hold_s: float = 4.4,
    ) -> None:
        self._text = (text or "").strip()
        if not self._text:
            return
        self._accent = QtGui.QColor(accent_hex)
        self._hold_s = max(1.6, float(hold_s))
        self._shown_at = time.monotonic()
        self._alpha = 0.0

        font = QtGui.QFont("Noto Serif CJK SC", 10)
        font.setBold(True)
        fm = QtGui.QFontMetrics(font)
        text_w = fm.horizontalAdvance(self._text)
        w = max(240, min(720, text_w + 48))
        h = 36

        if screen_geo is None:
            scr = QtWidgets.QApplication.screenAt(QtGui.QCursor.pos()) or QtWidgets.QApplication.primaryScreen()
            screen_geo = scr.geometry() if scr else QtCore.QRect(0, 0, 1280, 720)
        x = screen_geo.x() + (screen_geo.width() - w) // 2
        y = screen_geo.y() + 18
        self.setGeometry(x, y, w, h)
        self.show()
        set_x11_click_through(self, True)
        if not self._timer.isActive():
            self._timer.start()
        self.update()

    def _tick(self) -> None:
        age = time.monotonic() - self._shown_at
        if age < 0.14:
            self._alpha = age / 0.14
        elif age < self._hold_s:
            self._alpha = 1.0
        elif age < self._hold_s + 0.45:
            self._alpha = max(0.0, 1.0 - (age - self._hold_s) / 0.45)
        else:
            self._timer.stop()
            self.hide()
            return
        self.update()

    def paintEvent(self, event: QtGui.QPaintEvent) -> None:
        if self._alpha <= 0.01:
            return
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.Antialiasing, True)
        r = QtCore.QRectF(self.rect()).adjusted(1.0, 1.0, -1.0, -1.0)

        bg = QtGui.QColor(18, 18, 17, int(226 * self._alpha))
        border = QtGui.QColor(self._accent.red(), self._accent.green(), self._accent.blue(), int(200 * self._alpha))
        p.setPen(QtGui.QPen(border, 1.1))
        p.setBrush(bg)
        p.drawRoundedRect(r, 17.0, 17.0)

        # Left accent dot
        p.setPen(QtCore.Qt.NoPen)
        dot = QtGui.QColor(self._accent.red(), self._accent.green(), self._accent.blue(), int(245 * self._alpha))
        p.setBrush(dot)
        p.drawEllipse(QtCore.QPointF(18.0, r.center().y()), 3.6, 3.6)

        font = QtGui.QFont("Noto Serif CJK SC", 10)
        font.setBold(True)
        p.setFont(font)
        p.setPen(QtGui.QColor(238, 235, 228, int(248 * self._alpha)))
        text_rect = r.adjusted(30.0, 0.0, -16.0, 0.0)
        elided = QtGui.QFontMetrics(font).elidedText(self._text, QtCore.Qt.ElideRight, int(text_rect.width()))
        p.drawText(text_rect, QtCore.Qt.AlignVCenter | QtCore.Qt.AlignLeft, elided)
        p.end()


class _OverlayAiWorker(QtCore.QObject):
    finished = QtCore.pyqtSignal(str, object, bool, bool)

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


class ScreenInkOverlay(QtWidgets.QWidget):
    """Zero-window full-screen transparent ink layer over the active monitor."""

    def __init__(
        self,
        store: InkStore,
        *,
        bridge: ContextBridge | None = None,
        cfg: dict[str, Any] | None = None,
        standalone: bool = True,
        initial_mode: str = "direct",
    ):
        super().__init__()
        self.store = store
        self.bridge = bridge or ContextBridge()
        self.cfg = cfg or load_config()
        self.standalone = standalone

        flags = QtCore.Qt.FramelessWindowHint | QtCore.Qt.WindowStaysOnTopHint | QtCore.Qt.Tool
        self.setWindowFlags(flags)
        self.setAttribute(QtCore.Qt.WA_TranslucentBackground, True)
        self.setAttribute(QtCore.Qt.WA_NoSystemBackground, True)
        self.setAttribute(QtCore.Qt.WA_TabletTracking, True)
        self.setMouseTracking(True)
        self.setFocusPolicy(QtCore.Qt.StrongFocus)
        self.setCursor(QtCore.Qt.CrossCursor)

        self.mode = initial_mode if initial_mode in ("direct", "start", "fidget") else "direct"
        self.color_role = str(self.cfg.get("default_ink", "redline"))  # redline | ink
        self.eraser_mode = False
        self.auto_catch_enabled = bool(self.cfg.get("auto_catch_enabled", True))
        self.auto_catch_s = float(self.cfg.get("auto_catch_seconds", 1.5))
        self.fidget_fade_s = float(self.cfg.get("fidget_fade_seconds", 4.2))

        self.strokes: list[Stroke] = []
        self._active_stroke: Stroke | None = None
        self._fidget_strokes: list[_TrailStroke] = []
        self._active_fidget: _TrailStroke | None = None
        self._ripples: list[_Ripple] = []
        self._particles: list[tuple[float, float, float, float]] = []

        self._screen_snapshot: QtGui.QPixmap | None = None
        self._active_geo = QtCore.QRect(0, 0, 1280, 720)
        self._focus = ActiveFocus()
        self._focus_offset = 0
        self._custom_tiny_step = ""

        self._tablet_down = False
        self._mouse_down = False
        self._slashing_pill = False
        self._pill_rect = QtCore.QRect()
        self._hover_pos: QtCore.QPointF | None = None
        self._page_t0 = time.monotonic()
        self._last_pt_time = 0.0
        self._last_pt_pos: tuple[float, float] | None = None

        # Auto-catch countdown & graceful ink dissolve animation states
        self._idle_deadline = 0.0  # monotonic timestamp when auto-catch triggers
        self._dissolve_start = 0.0
        self._dissolve_dur = 0.36
        self._dissolving = False
        self._dissolve_strokes: list[Stroke] = []
        self._celebrate_until = 0.0

        self.toast = AmbientToastPill()
        self._workers: list[tuple[QtCore.QThread, _OverlayAiWorker]] = []

        self._frame_timer = QtCore.QTimer(self)
        self._frame_timer.setInterval(20)
        self._frame_timer.timeout.connect(self._on_tick)

    def _current_accent(self) -> QtGui.QColor:
        if self.mode == "fidget":
            return QtGui.QColor(99, 214, 172)     # Sage emerald stimming glow
        if self.mode == "start":
            return QtGui.QColor(224, 92, 82)      # Warm crimson anti-paralysis accent
        return QtGui.QColor(194, 163, 107)        # DX antique brass

    def activate_on_active_monitor(self, mode: str | None = None) -> None:
        """Grab clean background of active monitor and silently activate transparent ink layer."""
        if mode in ("direct", "park", "screen"):
            self.mode = "direct"
        elif mode in ("start", "fidget"):
            self.mode = mode

        self.store.drift_old_items(float(self.cfg.get("drift_hours", 48)))
        self._focus = self.bridge.pick_single_task(offset=self._focus_offset)

        # Grab clean monitor snapshot BEFORE showing overlay so screen content stays pristine
        if self.isVisible():
            self.hide()
            QtWidgets.QApplication.processEvents()

        scr = QtWidgets.QApplication.screenAt(QtGui.QCursor.pos()) or QtWidgets.QApplication.primaryScreen()
        geo = scr.geometry() if scr else QtCore.QRect(0, 0, 1280, 720)
        self._active_geo = geo
        if scr is not None and os.environ.get("QT_QPA_PLATFORM") != "offscreen":
            try:
                self._screen_snapshot = scr.grabWindow(0, geo.x(), geo.y(), geo.width(), geo.height())
            except Exception:
                self._screen_snapshot = None

        self.strokes.clear()
        self._active_stroke = None
        self._dissolving = False
        self._dissolve_strokes.clear()
        self._idle_deadline = 0.0
        self._page_t0 = time.monotonic()

        self.setGeometry(geo)
        self.show()
        set_x11_click_through(self, False)
        self.raise_()
        self.activateWindow()
        if not self._frame_timer.isActive():
            self._frame_timer.start()
        self.update()

    def dismiss_immediately(self) -> None:
        """Cancel writing and immediately restore 100% click-through desktop."""
        self._idle_deadline = 0.0
        self._active_stroke = None
        self.strokes.clear()
        self._fidget_strokes.clear()
        self._ripples.clear()
        self._dissolving = False
        set_x11_click_through(self, True)
        self._frame_timer.stop()
        if self.standalone:
            self.close()
        else:
            self.hide()

    def _begin_dissolve(self, strokes_copy: list[Stroke]) -> None:
        """Pass clicks through IMMEDIATELY while ink softly evaporates over live apps."""
        self._dissolving = True
        self._dissolve_start = time.monotonic()
        self._dissolve_strokes = strokes_copy
        self._idle_deadline = 0.0
        self.strokes.clear()
        self._active_stroke = None
        # Zero-latency click-through restoration BEFORE fade finishes!
        set_x11_click_through(self, True)
        if not self._frame_timer.isActive():
            self._frame_timer.start()
        self.update()

    def _on_tick(self) -> None:
        now = time.monotonic()
        dirty = False

        # 1. Check auto-catch countdown
        if (
            self.auto_catch_enabled
            and not self._dissolving
            and self.mode != "fidget"
            and self._idle_deadline > 0.0
            and self._active_stroke is None
        ):
            dirty = True
            if now >= self._idle_deadline:
                self.catch_and_dissolve(use_ai=True)
                return

        # 2. Ink dissolve fade-out
        if self._dissolving:
            dirty = True
            if (now - self._dissolve_start) >= self._dissolve_dur:
                self._dissolving = False
                self._dissolve_strokes.clear()
                self._frame_timer.stop()
                if self.standalone:
                    self.close()
                else:
                    self.hide()
                return

        # 3. Fidget trails & ripples
        if self.mode == "fidget" or self._fidget_strokes or self._ripples:
            fade = max(1.2, float(self.fidget_fade_s))
            self._fidget_strokes = [fs for fs in self._fidget_strokes if (now - fs.created_at) < fade]
            self._ripples = [rp for rp in self._ripples if (now - rp.created_at) < 1.15]
            dirty = True

        # 4. Dopamine slash particles
        if self._particles:
            if now >= self._celebrate_until:
                self._particles.clear()
            else:
                dt = 0.02
                self._particles = [
                    (x + vx * dt, y + vy * dt, vx * 0.94, vy * 0.94 + 140 * dt)
                    for x, y, vx, vy in self._particles
                ]
            dirty = True

        if dirty:
            self.update()

    def _erase_at(self, x: float, y: float, radius: float = 20.0) -> None:
        r2 = radius * radius
        kept = [s for s in self.strokes if not any(((p.x - x) ** 2 + (p.y - y) ** 2) <= r2 for p in s.points)]
        if len(kept) != len(self.strokes):
            self.strokes = kept
            self._idle_deadline = (time.monotonic() + self.auto_catch_s) if (self.strokes and self.auto_catch_enabled) else 0.0
            self.update()

    def _begin_point(self, x: float, y: float, pressure: float, tx: float, ty: float, is_eraser: bool) -> None:
        if self._dissolving:
            return
        now = time.monotonic()
        self._idle_deadline = 0.0  # pause auto-catch while actively writing

        # Check if user started a horizontal slash directly across the top single-task Micro-Pill!
        if self._pill_rect.contains(int(x), int(y)) and not is_eraser and self.mode != "fidget":
            self._slashing_pill = True
            self._active_stroke = Stroke(
                points=[StrokePoint(x=x, y=y, pressure=pressure, tilt_x=tx, tilt_y=ty, t=0.0)],
                color_role="redline",
                base_width=4.2,
            )
            self.update()
            return

        if not self.strokes and self._active_stroke is None:
            self._page_t0 = now
        rel_t = max(0.0, now - self._page_t0)

        if self.mode == "fidget":
            pt = StrokePoint(x=x, y=y, pressure=pressure, tilt_x=tx, tilt_y=ty, t=rel_t)
            self._active_fidget = _TrailStroke(points=[pt], created_at=now)
            self._ripples.append(_Ripple(x=x, y=y, created_at=now, max_radius=28.0 + 36.0 * pressure))
            self.update()
            return

        if is_eraser or self.eraser_mode:
            self._erase_at(x, y)
            return

        base_w = 3.8 if self.color_role == "redline" else 3.4
        self._active_stroke = Stroke(
            points=[StrokePoint(x=x, y=y, pressure=pressure, tilt_x=tx, tilt_y=ty, t=rel_t)],
            color_role=self.color_role,
            base_width=base_w,
        )
        self._last_pt_time = now
        self._last_pt_pos = (x, y)
        self.update()

    def _move_point(self, x: float, y: float, pressure: float, tx: float, ty: float, is_eraser: bool) -> None:
        if self._dissolving:
            return
        now = time.monotonic()
        rel_t = max(0.0, now - self._page_t0)

        if self.mode == "fidget" and self._active_fidget is not None:
            last = self._active_fidget.points[-1]
            if math.hypot(x - last.x, y - last.y) >= 1.5:
                self._active_fidget.points.append(StrokePoint(x=x, y=y, pressure=pressure, tilt_x=tx, tilt_y=ty, t=rel_t))
                self._active_fidget.created_at = now
                self.update()
            return

        if is_eraser or self.eraser_mode:
            self._erase_at(x, y)
            return

        if self._active_stroke is None:
            return
        last = self._active_stroke.points[-1]
        if math.hypot(x - last.x, y - last.y) < 1.2:
            return
        self._active_stroke.points.append(StrokePoint(x=x, y=y, pressure=pressure, tilt_x=tx, tilt_y=ty, t=rel_t))
        self._last_pt_time = now
        self._last_pt_pos = (x, y)
        self.update()

    def _end_point(self) -> None:
        now = time.monotonic()
        if self.mode == "fidget":
            if self._active_fidget is not None:
                self._active_fidget.created_at = now
                if self._active_fidget.points:
                    ep = self._active_fidget.points[-1]
                    self._ripples.append(_Ripple(x=ep.x, y=ep.y, created_at=now, max_radius=46.0))
                self._fidget_strokes.append(self._active_fidget)
                self._active_fidget = None
                self.update()
            return

        if self._slashing_pill and self._active_stroke is not None:
            stroke = self._active_stroke
            self._active_stroke = None
            self._slashing_pill = False
            is_slash, peak_p = detect_slash_gesture(stroke, float(self._pill_rect.width()), float(self._pill_rect.height()))
            if is_slash:
                self._complete_active_focus_by_slash(peak_p)
            self.update()
            return

        if self._active_stroke is not None:
            self.strokes.append(self._active_stroke)
            self._active_stroke = None
            if self.auto_catch_enabled:
                self._idle_deadline = now + max(0.6, float(self.auto_catch_s))
            self.update()

    def _complete_active_focus_by_slash(self, peak_pressure: float) -> None:
        title = self._custom_tiny_step or self._focus.todo_title
        if not title:
            return
        todo_id = "" if self._custom_tiny_step else self._focus.todo_id
        play_sfx("slash", enabled=bool(self.cfg.get("sound_enabled", True)))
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
        self._focus = self.bridge.pick_single_task(offset=self._focus_offset)

        cx = self._pill_rect.center().x()
        cy = self._pill_rect.center().y()
        self._celebrate_until = time.monotonic() + 0.6
        self._particles = [
            (cx + random.uniform(-110, 110), cy + random.uniform(-8, 8), random.uniform(-170, 170), random.uniform(-90, 90))
            for _ in range(24)
        ]
        self.toast.popup_message(f"⚔ 暴划达成！已记入微胜利：{title[:34]}", screen_geo=self._active_geo, accent_hex="#74C69D")

    def _synthetic_pressure(self, x: float, y: float) -> float:
        now = time.monotonic()
        if self._last_pt_pos is None or self._last_pt_time <= 0:
            return 0.58
        dist = math.hypot(x - self._last_pt_pos[0], y - self._last_pt_pos[1])
        dt = max(0.008, now - self._last_pt_time)
        return max(0.26, min(0.86, 0.80 - min(dist / dt, 1400.0) / 2500.0))

    def tabletEvent(self, event: QtGui.QTabletEvent) -> None:
        pos = event.posF()
        self._hover_pos = pos
        is_eraser = event.pointerType() == QtGui.QTabletEvent.Eraser
        p = max(0.06, min(1.0, float(event.pressure())))
        tx, ty = float(event.xTilt()), float(event.yTilt())
        et = event.type()
        if et == QtCore.QEvent.TabletPress:
            if event.button() == QtCore.Qt.RightButton:
                self.catch_and_dissolve(use_ai=True)
                event.accept()
                return
            self._tablet_down = True
            self._begin_point(pos.x(), pos.y(), p, tx, ty, is_eraser)
            event.accept()
            return
        if et == QtCore.QEvent.TabletMove:
            if self._tablet_down:
                self._move_point(pos.x(), pos.y(), p, tx, ty, is_eraser)
            event.accept()
            return
        if et == QtCore.QEvent.TabletRelease:
            if self._tablet_down:
                self._tablet_down = False
                self._end_point()
            event.accept()
            return
        super().tabletEvent(event)

    def mousePressEvent(self, event: QtGui.QMouseEvent) -> None:
        if self._tablet_down:
            return
        if event.button() == QtCore.Qt.RightButton:
            self.catch_and_dissolve(use_ai=True)
            event.accept()
            return
        if event.button() != QtCore.Qt.LeftButton:
            return
        pos = event.localPos()
        self._mouse_down = True
        self._begin_point(pos.x(), pos.y(), 0.60, 0.0, 0.0, False)
        event.accept()

    def mouseMoveEvent(self, event: QtGui.QMouseEvent) -> None:
        pos = event.localPos()
        self._hover_pos = pos
        if self._tablet_down or not self._mouse_down:
            return
        self._move_point(pos.x(), pos.y(), self._synthetic_pressure(pos.x(), pos.y()), 0.0, 0.0, False)
        event.accept()

    def mouseReleaseEvent(self, event: QtGui.QMouseEvent) -> None:
        if self._tablet_down or not self._mouse_down:
            return
        if event.button() == QtCore.Qt.LeftButton:
            self._mouse_down = False
            self._end_point()
            event.accept()

    def _export_context_crop(self, strokes: list[Stroke], out_path: Path) -> Path:
        """Composite tight context-cropped screen region + crisp haloed strokes for VLM."""
        out_path.parent.mkdir(parents=True, exist_ok=True)
        w = max(1, self.width())
        h = max(1, self.height())
        pad = int(self.cfg.get("context_padding_px", 150))
        cx, cy, cw, ch = compute_crop_rect(strokes, w, h, pad_x=pad, pad_y=max(100, pad - 30))

        img = QtGui.QImage(cw, ch, QtGui.QImage.Format_ARGB32)
        if self._screen_snapshot is not None and not self._screen_snapshot.isNull():
            cropped = self._screen_snapshot.copy(cx, cy, cw, ch)
            painter = QtGui.QPainter(img)
            painter.drawPixmap(0, 0, cropped)
        else:
            img.fill(QtGui.QColor("#FAF9F5"))
            painter = QtGui.QPainter(img)

        for s in strokes:
            _draw_haloed_stroke(painter, s, alpha_scale=1.0, offset_x=float(cx), offset_y=float(cy))
        painter.end()
        img.save(str(out_path), "PNG")
        return out_path

    def catch_and_dissolve(self, *, use_ai: bool = True) -> None:
        if self._dissolving:
            return
        if self.mode == "fidget" or not self.strokes:
            self.dismiss_immediately()
            return

        strokes_copy = list(self.strokes)
        kin = analyze_strokes(strokes_copy)
        ts_tag = datetime.now().strftime("%Y%m%d-%H%M%S")
        png_path = get_pages_dir() / f"ink-{ts_tag}.png"
        self._export_context_crop(strokes_copy, png_path)

        page = self.store.create_page(
            mode=self.mode,
            workspace_root=self._focus.workspace_root,
            workspace_name=self._focus.workspace_name,
            png_path=str(png_path),
            strokes_data=[s.to_dict() for s in strokes_copy],
            kinematics=kin.to_dict(),
            mood_state=kin.suggested_mood,
            ai_status="pending" if use_ai else "saved_only",
        )
        play_sfx("catch", enabled=bool(self.cfg.get("sound_enabled", True)))
        self._begin_dissolve(strokes_copy)

        if not use_ai or not self.cfg.get("ai_enabled", True):
            self.toast.popup_message(f"✓ 笔迹已收好 ({page['id']})", screen_geo=self._active_geo)
            return

        self.toast.popup_message("⚡ 已收墨，后台静默解析中…", screen_geo=self._active_geo, hold_s=2.4)
        thread = QtCore.QThread(self)
        worker = _OverlayAiWorker(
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
        worker.finished.connect(self._on_ai_done)
        worker.finished.connect(thread.quit)
        self._workers.append((thread, worker))
        thread.start()

    def _on_ai_done(self, page_id: str, res: ParseResult, synced_note: bool, synced_todo: bool) -> None:
        if res.ok and res.one_tiny_step:
            self._custom_tiny_step = res.one_tiny_step
        sync_tags = []
        if synced_note:
            sync_tags.append("Note")
        if synced_todo:
            sync_tags.append("Todo")
        suffix = f" [→{'+'.join(sync_tags)}]" if sync_tags else ""
        msg = f"✦ {res.reply_one_liner}"
        if res.one_tiny_step and res.one_tiny_step not in msg:
            msg += f" · 🎯 {res.one_tiny_step[:28]}"
        msg += suffix
        accent = "#74C69D" if res.ok else "#C2A36B"
        self.toast.popup_message(msg, screen_geo=self._active_geo, accent_hex=accent, hold_s=5.0)
        self._workers = [(th, wk) for th, wk in self._workers if th.isRunning()]

    def notify_wait_complete(self, message: str = "后台任务跑完了，回来继续！") -> None:
        play_sfx("ready", enabled=bool(self.cfg.get("sound_enabled", True)))
        if self.isVisible() and self.mode == "fidget":
            self.dismiss_immediately()
        self.toast.popup_message(f"🔔 {message}", screen_geo=self._active_geo, accent_hex="#74C69D", hold_s=5.2)

    def keyPressEvent(self, event: QtGui.QKeyEvent) -> None:
        key = event.key()
        if key == QtCore.Qt.Key_Escape:
            self.dismiss_immediately()
            return
        if key in (QtCore.Qt.Key_Return, QtCore.Qt.Key_Enter):
            self.catch_and_dissolve(use_ai=True)
            return
        if key == QtCore.Qt.Key_1:
            self.color_role = "redline"
            self.eraser_mode = False
            self.update()
            return
        if key == QtCore.Qt.Key_2:
            self.color_role = "ink"
            self.eraser_mode = False
            self.update()
            return
        if key == QtCore.Qt.Key_E:
            self.eraser_mode = not self.eraser_mode
            self.update()
            return
        if key == QtCore.Qt.Key_Z and self.strokes:
            self.strokes.pop()
            self._idle_deadline = (time.monotonic() + self.auto_catch_s) if (self.strokes and self.auto_catch_enabled) else 0.0
            self.update()
            return
        if key == QtCore.Qt.Key_C:
            self.strokes.clear()
            self._idle_deadline = 0.0
            self.update()
            return
        if key == QtCore.Qt.Key_A:
            self.auto_catch_enabled = not self.auto_catch_enabled
            self.cfg["auto_catch_enabled"] = self.auto_catch_enabled
            save_config(self.cfg)
            self._idle_deadline = (time.monotonic() + self.auto_catch_s) if (self.strokes and self.auto_catch_enabled) else 0.0
            self.update()
            return
        if key == QtCore.Qt.Key_F:
            self.mode = "direct" if self.mode == "fidget" else "fidget"
            self._idle_deadline = 0.0
            self.update()
            return
        if key == QtCore.Qt.Key_S:
            self.catch_and_dissolve(use_ai=False)
            return
        if key == QtCore.Qt.Key_Tab:
            self.mode = "start" if self.mode == "direct" else "direct"
            self.update()
            return
        super().keyPressEvent(event)

    def paintEvent(self, event: QtGui.QPaintEvent) -> None:
        painter = QtGui.QPainter(self)
        painter.setRenderHint(QtGui.QPainter.Antialiasing, True)
        rect = self.rect()
        now = time.monotonic()

        # Invisible 1/255 alpha veil while capturing ensures X11 delivers all tablet/mouse events reliably
        if not self._dissolving:
            painter.fillRect(rect, QtGui.QColor(0, 0, 0, 1))

        accent = self._current_accent()

        # 1. Subtle 2px screen perimeter glow (ONLY sign that direct-ink layer is live — zero window chrome!)
        if not self._dissolving:
            border_col = QtGui.QColor(accent.red(), accent.green(), accent.blue(), 175)
            painter.setPen(QtGui.QPen(border_col, 2.4))
            painter.setBrush(QtCore.Qt.NoBrush)
            painter.drawRect(rect.adjusted(1, 1, -1, -1))

        # 2. Floating ultra-slim Glass Micro-Pill at top-center (shows ONE focus task + auto-catch hairline)
        if not self._dissolving:
            focus_txt = (self._custom_tiny_step or self._focus.todo_title or "直接写或圈屏幕任意位置").strip()
            mode_tag = {"direct": "✦ 直写", "start": "⚡ 2min破冰", "fidget": "🌊 解压光轨"}.get(self.mode, "✦ 直写")
            ink_tag = "擦" if self.eraser_mode else ("红" if self.color_role == "redline" else "金")
            auto_tag = f"自动{self.auto_catch_s:.1f}s" if self.auto_catch_enabled else "手动Enter"
            pill_text = f"{mode_tag}  ·  {focus_txt[:34]}   [{ink_tag} | {auto_tag} | F解压 | Esc]"

            font = QtGui.QFont("Noto Sans CJK SC", 9)
            font.setBold(True)
            fm = QtGui.QFontMetrics(font)
            pw = max(360, min(rect.width() - 80, fm.horizontalAdvance(pill_text) + 46))
            ph = 32
            px = (rect.width() - pw) // 2
            py = 14
            self._pill_rect = QtCore.QRect(px, py, pw, ph)

            pill_alpha = 155 if self._active_stroke is not None else 218
            painter.setPen(QtGui.QPen(QtGui.QColor(accent.red(), accent.green(), accent.blue(), 170), 1.0))
            painter.setBrush(QtGui.QColor(18, 18, 17, pill_alpha))
            painter.drawRoundedRect(QtCore.QRectF(self._pill_rect), 16.0, 16.0)

            painter.setFont(font)
            painter.setPen(QtGui.QColor(238, 235, 228, 240 if self._active_stroke is None else 175))
            painter.drawText(
                self._pill_rect.adjusted(16, 0, -16, 0),
                QtCore.Qt.AlignVCenter | QtCore.Qt.AlignCenter,
                pill_text,
            )

            # Razor-thin 2px shrinking auto-catch progress bar along pill bottom
            if self._idle_deadline > now and self.auto_catch_s > 0:
                frac = max(0.0, min(1.0, (self._idle_deadline - now) / self.auto_catch_s))
                bar_w = int((pw - 32) * frac)
                painter.setPen(QtCore.Qt.NoPen)
                painter.setBrush(accent)
                painter.drawRoundedRect(QtCore.QRectF(px + 16, py + ph - 3, bar_w, 2.2), 1.0, 1.0)

        # 3. Render strokes (dissolving fade-out, fidget trails, or live screen strokes)
        if self._dissolving:
            frac = max(0.0, 1.0 - (now - self._dissolve_start) / max(0.05, self._dissolve_dur))
            alpha_scale = frac ** 1.4
            for s in self._dissolve_strokes:
                _draw_haloed_stroke(painter, s, alpha_scale=alpha_scale)
        elif self.mode == "fidget":
            fade = max(1.2, float(self.fidget_fade_s))
            all_fs = list(self._fidget_strokes)
            if self._active_fidget is not None:
                all_fs.append(self._active_fidget)
            for fs in all_fs:
                age = max(0.0, now - fs.created_at)
                a = max(0.0, 1.0 - (age / fade) ** 1.35)
                if a > 0.02:
                    _draw_haloed_stroke(painter, Stroke(points=fs.points, base_width=4.2), alpha_scale=a, glow_color=accent)
            for rp in self._ripples:
                age = max(0.0, now - rp.created_at)
                frac = min(1.0, age / 1.15)
                alpha = int(155 * (1.0 - frac))
                if alpha > 2:
                    rad = 6.0 + rp.max_radius * (1.0 - (1.0 - frac) ** 2)
                    painter.setPen(QtGui.QPen(QtGui.QColor(accent.red(), accent.green(), accent.blue(), alpha), 1.5))
                    painter.setBrush(QtCore.Qt.NoBrush)
                    painter.drawEllipse(QtCore.QPointF(rp.x, rp.y), rad, rad)
        else:
            for s in self.strokes:
                _draw_haloed_stroke(painter, s)
            if self._active_stroke is not None:
                _draw_haloed_stroke(painter, self._active_stroke)

        # 4. Dopamine slash particles
        if self._particles:
            painter.setPen(QtCore.Qt.NoPen)
            for idx, (x, y, _, _) in enumerate(self._particles):
                col = QtGui.QColor(116, 198, 157, 230) if idx % 2 == 0 else QtGui.QColor(194, 163, 107, 230)
                painter.setBrush(col)
                painter.drawEllipse(QtCore.QPointF(x, y), 3.0, 3.0)

        painter.end()

    def render_overlay_preview(self, out_path: str | Path, *, demo: bool = True) -> Path:
        """Render a realistic composited preview showing direct transparent ink over an IDE screen."""
        w, h = 1120, 660
        self.setGeometry(0, 0, w, h)
        if demo:
            self._custom_tiny_step = "只打开 canvas.py 搜 pressure（⚔横划完成）"
            self.auto_catch_enabled = True
            self._idle_deadline = time.monotonic() + 1.05

            # Circle around simulated code snippet + arrow + handwritten note
            circle = Stroke(
                points=[
                    StrokePoint(345 + 150 * math.cos(a), 275 + 48 * math.sin(a), 0.70 + 0.18 * math.sin(a * 2), t=i * 0.02)
                    for i, a in enumerate([k * 0.22 for k in range(30)])
                ],
                color_role="redline",
                base_width=3.8,
            )
            arrow = Stroke(
                points=[
                    StrokePoint(508, 280, 0.72, t=0.8),
                    StrokePoint(575, 295, 0.84, t=0.9),
                    StrokePoint(642, 318, 0.90, t=1.0),
                    StrokePoint(622, 300, 0.75, t=1.06),
                    StrokePoint(642, 318, 0.86, t=1.12),
                    StrokePoint(618, 326, 0.72, t=1.18),
                ],
                color_role="redline",
                base_width=3.8,
            )
            qmark = Stroke(
                points=[
                    StrokePoint(675, 298, 0.65, t=1.3),
                    StrokePoint(695, 286, 0.78, t=1.36),
                    StrokePoint(712, 300, 0.80, t=1.42),
                    StrokePoint(694, 320, 0.76, t=1.50),
                    StrokePoint(694, 338, 0.68, t=1.56),
                ],
                color_role="ink",
                base_width=3.6,
            )
            dot = Stroke(points=[StrokePoint(694, 355, 0.85, t=1.65)], color_role="ink", base_width=4.4)
            self.strokes = [circle, arrow, qmark, dot]

        # Build a clean simulated dark IDE desktop underneath so transparent fusion is unmistakably visible
        base_img = QtGui.QImage(w, h, QtGui.QImage.Format_ARGB32)
        base_img.fill(QtGui.QColor("#17191E"))
        bp = QtGui.QPainter(base_img)
        bp.setRenderHint(QtGui.QPainter.Antialiasing, True)
        # Simulated left sidebar + code editor pane
        bp.fillRect(0, 0, 195, h, QtGui.QColor("#121419"))
        bp.setPen(QtGui.QPen(QtGui.QColor("#252932"), 1))
        bp.drawLine(195, 0, 195, h)
        mono = QtGui.QFont("JetBrains Mono", 10)
        bp.setFont(mono)
        sidebar_lines = ["EXPLORER", "  src/dx_ink/", "    overlay.py", "    canvas.py", "    kinematics.py", "    ai_client.py", "    daemon.py"]
        for i, ln in enumerate(sidebar_lines):
            bp.setPen(QtGui.QColor("#6E7685" if i == 0 else ("#D7DCE6" if "overlay" in ln else "#8E96A5")))
            bp.drawText(20, 88 + i * 28, ln)
        code_lines = [
            "def _on_tick(self) -> None:",
            "    now = time.monotonic()",
            "    if self.auto_catch_enabled and now >= self._idle_deadline:",
            "        self.catch_and_dissolve(use_ai=True)",
            "        return",
            "",
            "    # Zero-latency click-through while ink evaporates",
            "    if self._dissolving:",
            "        set_x11_click_through(self, True)",
            "        alpha = max(0.0, 1.0 - (now - self._dissolve_start) / 0.36)",
        ]
        for i, ln in enumerate(code_lines):
            bp.setPen(QtGui.QColor("#525966"))
            bp.drawText(218, 170 + i * 32, f"{i + 42:>2}")
            bp.setPen(QtGui.QColor("#7F8C9E" if ln.strip().startswith("#") else "#CBD3E1"))
            bp.drawText(252, 170 + i * 32, ln)

        # Render our transparent ScreenInkOverlay right on top of the simulated IDE!
        self.show()
        QtWidgets.QApplication.processEvents()
        self.render(bp, QtCore.QPoint(0, 0), QtGui.QRegion(), QtWidgets.QWidget.DrawChildren)
        # Direct paintEvent invocation onto composite painter
        overlay_pm = self.grab()
        bp.drawPixmap(0, 0, overlay_pm)
        bp.end()

        target = Path(out_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        base_img.save(str(target), "PNG")
        return target
