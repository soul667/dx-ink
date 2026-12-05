"""PyQt5 drawing-tablet ink canvas (QTabletEvent pressure/tilt/eraser), fidget trails, and slash banner."""
from __future__ import annotations

from dataclasses import dataclass, field
import math
from pathlib import Path
import random
import time

from PyQt5 import QtCore, QtGui, QtWidgets

from .kinematics import Stroke, StrokeKinematics, StrokePoint, analyze_strokes, detect_slash_gesture
from .tokens import MONO_CSS, SERIF_CSS, Theme, PAPER_THEME


@dataclass
class _FidgetStroke:
    points: list[StrokePoint] = field(default_factory=list)
    created_at: float = 0.0
    color_role: str = "glow"


@dataclass
class _Ripple:
    x: float
    y: float
    created_at: float
    max_radius: float = 48.0


def _qcolor(hex_str: str, alpha: int = 255) -> QtGui.QColor:
    c = QtGui.QColor(hex_str)
    c.setAlpha(max(0, min(255, alpha)))
    return c


def _draw_stroke(painter: QtGui.QPainter, stroke: Stroke, color: QtGui.QColor) -> None:
    pts = stroke.points
    if not pts:
        return
    painter.setRenderHint(QtGui.QPainter.Antialiasing, True)
    if len(pts) == 1:
        p = pts[0]
        r = max(1.0, stroke.base_width * (0.4 + 0.9 * (p.pressure ** 0.85)) * 0.5)
        painter.setPen(QtCore.Qt.NoPen)
        painter.setBrush(color)
        painter.drawEllipse(QtCore.QPointF(p.x, p.y), r, r)
        return

    painter.setBrush(QtCore.Qt.NoBrush)
    prev_mid = QtCore.QPointF(pts[0].x, pts[0].y)
    for i in range(1, len(pts)):
        p0 = pts[i - 1]
        p1 = pts[i]
        mid = QtCore.QPointF((p0.x + p1.x) * 0.5, (p0.y + p1.y) * 0.5)
        pressure = max(0.08, min(1.0, (p0.pressure + p1.pressure) * 0.5))
        tilt_boost = 1.0 + min(0.35, (abs(p1.tilt_x) + abs(p1.tilt_y)) / 180.0)
        width = max(1.1, stroke.base_width * (0.32 + 1.18 * (pressure ** 0.85)) * tilt_boost)

        path = QtGui.QPainterPath(prev_mid)
        path.quadTo(QtCore.QPointF(p0.x, p0.y), mid)
        pen = QtGui.QPen(color, width, QtCore.Qt.SolidLine, QtCore.Qt.RoundCap, QtCore.Qt.RoundJoin)
        painter.setPen(pen)
        painter.drawPath(path)
        prev_mid = mid

    last = pts[-1]
    pen = QtGui.QPen(
        color,
        max(1.1, stroke.base_width * (0.32 + 1.18 * (max(0.08, last.pressure) ** 0.85))),
        QtCore.Qt.SolidLine,
        QtCore.Qt.RoundCap,
        QtCore.Qt.RoundJoin,
    )
    painter.setPen(pen)
    painter.drawLine(prev_mid, QtCore.QPointF(last.x, last.y))


class InkCanvas(QtWidgets.QWidget):
    """Smooth high-DPI pressure-sensitive canvas supporting QTabletEvent, eraser flip, and fidget mode."""

    strokesChanged = QtCore.pyqtSignal(int)
    telemetryChanged = QtCore.pyqtSignal(str, float, str)  # device_label, pressure, mood_hint
    catchRequested = QtCore.pyqtSignal()

    def __init__(self, theme: Theme = PAPER_THEME, parent: QtWidgets.QWidget | None = None):
        super().__init__(parent)
        self.setAttribute(QtCore.Qt.WA_StaticContents, False)
        self.setAttribute(QtCore.Qt.WA_TabletTracking, True)
        self.setMouseTracking(True)
        self.setFocusPolicy(QtCore.Qt.StrongFocus)
        self.setCursor(QtCore.Qt.CrossCursor)

        self.theme = theme
        self.grid_style = "dot"  # dot | lined | blank
        self.mode = "park"       # park | start | fidget | screen
        self.color_role = "ink"  # ink | redline
        self.eraser_mode = False
        self.fidget_fade_s = 4.2

        self.strokes: list[Stroke] = []
        self._active_stroke: Stroke | None = None
        self._fidget_strokes: list[_FidgetStroke] = []
        self._active_fidget: _FidgetStroke | None = None
        self._ripples: list[_Ripple] = []

        self._page_t0 = time.monotonic()
        self._last_pt_time = 0.0
        self._last_pt_pos: tuple[float, float] | None = None
        self._tablet_down = False
        self._mouse_down = False
        self._hover_pos: QtCore.QPointF | None = None
        self._backdrop_pixmap: QtGui.QPixmap | None = None

        self._cache_pixmap: QtGui.QPixmap | None = None
        self._cache_dirty = True

        self._anim_timer = QtCore.QTimer(self)
        self._anim_timer.setInterval(25)
        self._anim_timer.timeout.connect(self._tick_fidget)

    def set_theme(self, theme: Theme) -> None:
        self.theme = theme
        self._cache_dirty = True
        self.update()

    def set_grid_style(self, grid: str) -> None:
        self.grid_style = grid if grid in ("dot", "lined", "blank") else "dot"
        self.update()

    def set_mode(self, mode: str) -> None:
        self.mode = mode
        if mode == "fidget":
            if not self._anim_timer.isActive():
                self._anim_timer.start()
        else:
            self._fidget_strokes.clear()
            self._ripples.clear()
            if self._anim_timer.isActive():
                self._anim_timer.stop()
        self.update()

    def set_backdrop(self, pixmap: QtGui.QPixmap | None) -> None:
        self._backdrop_pixmap = pixmap
        self.update()

    def set_color_role(self, role: str) -> None:
        self.color_role = "redline" if role == "redline" else "ink"
        self.eraser_mode = False

    def set_eraser(self, enabled: bool) -> None:
        self.eraser_mode = bool(enabled)

    def has_ink(self) -> bool:
        return bool(self.strokes)

    def clear_canvas(self) -> None:
        self.strokes.clear()
        self._active_stroke = None
        self._fidget_strokes.clear()
        self._active_fidget = None
        self._ripples.clear()
        self._page_t0 = time.monotonic()
        self._cache_dirty = True
        self.strokesChanged.emit(0)
        self.update()

    def undo(self) -> bool:
        if not self.strokes:
            return False
        self.strokes.pop()
        self._cache_dirty = True
        self.strokesChanged.emit(len(self.strokes))
        self.update()
        return True

    def load_strokes(self, strokes: list[Stroke]) -> None:
        self.strokes = list(strokes)
        self._cache_dirty = True
        self.strokesChanged.emit(len(self.strokes))
        self.update()

    def kinematics(self) -> StrokeKinematics:
        return analyze_strokes(self.strokes)

    def _stroke_color(self, role: str) -> QtGui.QColor:
        if role == "redline":
            return _qcolor(self.theme.ink_redline)
        return _qcolor(self.theme.ink_primary)

    def _rebuild_cache(self) -> None:
        w = max(1, self.width())
        h = max(1, self.height())
        dpr = self.devicePixelRatioF() or 1.0
        pm = QtGui.QPixmap(int(w * dpr), int(h * dpr))
        pm.setDevicePixelRatio(dpr)
        pm.fill(QtCore.Qt.transparent)
        painter = QtGui.QPainter(pm)
        for s in self.strokes:
            _draw_stroke(painter, s, self._stroke_color(s.color_role))
        painter.end()
        self._cache_pixmap = pm
        self._cache_dirty = False

    def resizeEvent(self, event: QtGui.QResizeEvent) -> None:
        self._cache_dirty = True
        super().resizeEvent(event)

    def _tick_fidget(self) -> None:
        now = time.monotonic()
        fade = max(1.2, float(self.fidget_fade_s))
        self._fidget_strokes = [fs for fs in self._fidget_strokes if (now - fs.created_at) < fade]
        self._ripples = [rp for rp in self._ripples if (now - rp.created_at) < 1.2]
        if self.mode == "fidget" or self._fidget_strokes or self._ripples:
            self.update()

    def _erase_at(self, x: float, y: float, radius: float = 18.0) -> bool:
        r2 = radius * radius
        kept: list[Stroke] = []
        removed = False
        for stroke in self.strokes:
            hit = any(((p.x - x) ** 2 + (p.y - y) ** 2) <= r2 for p in stroke.points)
            if hit:
                removed = True
            else:
                kept.append(stroke)
        if removed:
            self.strokes = kept
            self._cache_dirty = True
            self.strokesChanged.emit(len(self.strokes))
            self.update()
        return removed

    def _begin_point(self, x: float, y: float, pressure: float, tx: float, ty: float, is_eraser: bool, dev: str) -> None:
        now = time.monotonic()
        if not self.strokes and self._active_stroke is None:
            self._page_t0 = now
        rel_t = max(0.0, now - self._page_t0)

        if self.mode == "fidget":
            pt = StrokePoint(x=x, y=y, pressure=pressure, tilt_x=tx, tilt_y=ty, t=rel_t)
            self._active_fidget = _FidgetStroke(points=[pt], created_at=now)
            self._ripples.append(_Ripple(x=x, y=y, created_at=now, max_radius=28.0 + 36.0 * pressure))
            if not self._anim_timer.isActive():
                self._anim_timer.start()
            self.telemetryChanged.emit(dev, pressure, "fidget")
            self.update()
            return

        if is_eraser or self.eraser_mode:
            self._erase_at(x, y)
            self.telemetryChanged.emit(f"{dev}·擦", pressure, "eraser")
            return

        pt = StrokePoint(x=x, y=y, pressure=pressure, tilt_x=tx, tilt_y=ty, t=rel_t)
        base_w = 3.6 if self.color_role == "redline" else 3.1
        self._active_stroke = Stroke(points=[pt], color_role=self.color_role, base_width=base_w)
        self._last_pt_time = now
        self._last_pt_pos = (x, y)
        self.telemetryChanged.emit(dev, pressure, "")
        self.update()

    def _move_point(self, x: float, y: float, pressure: float, tx: float, ty: float, is_eraser: bool, dev: str) -> None:
        now = time.monotonic()
        rel_t = max(0.0, now - self._page_t0)

        if self.mode == "fidget":
            if self._active_fidget is not None:
                last = self._active_fidget.points[-1]
                if math.hypot(x - last.x, y - last.y) >= 1.5:
                    self._active_fidget.points.append(
                        StrokePoint(x=x, y=y, pressure=pressure, tilt_x=tx, tilt_y=ty, t=rel_t)
                    )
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
        self._active_stroke.points.append(
            StrokePoint(x=x, y=y, pressure=pressure, tilt_x=tx, tilt_y=ty, t=rel_t)
        )
        self._last_pt_time = now
        self._last_pt_pos = (x, y)
        self.telemetryChanged.emit(dev, pressure, "")
        self.update()

    def _end_point(self, dev: str) -> None:
        now = time.monotonic()
        if self.mode == "fidget":
            if self._active_fidget is not None:
                self._active_fidget.created_at = now
                if self._active_fidget.points:
                    end_pt = self._active_fidget.points[-1]
                    self._ripples.append(_Ripple(x=end_pt.x, y=end_pt.y, created_at=now, max_radius=46.0))
                self._fidget_strokes.append(self._active_fidget)
                self._active_fidget = None
                self.update()
            return

        if self._active_stroke is not None:
            self.strokes.append(self._active_stroke)
            self._active_stroke = None
            self._cache_dirty = True
            kin = self.kinematics()
            self.strokesChanged.emit(len(self.strokes))
            self.telemetryChanged.emit(dev, kin.mean_pressure, kin.suggested_mood)
            self.update()

    def _synthetic_mouse_pressure(self, x: float, y: float) -> float:
        now = time.monotonic()
        if self._last_pt_pos is None or self._last_pt_time <= 0:
            return 0.55
        dist = math.hypot(x - self._last_pt_pos[0], y - self._last_pt_pos[1])
        dt = max(0.008, now - self._last_pt_time)
        speed = dist / dt
        # Slower strokes feel heavier, fast flicks taper cleanly
        return max(0.24, min(0.84, 0.78 - min(speed, 1400.0) / 2600.0))

    def tabletEvent(self, event: QtGui.QTabletEvent) -> None:
        pos = event.posF()
        self._hover_pos = pos
        is_eraser = event.pointerType() == QtGui.QTabletEvent.Eraser
        pressure = max(0.05, min(1.0, float(event.pressure())))
        tx = float(event.xTilt())
        ty = float(event.yTilt())
        etype = event.type()

        if etype == QtCore.QEvent.TabletPress:
            if event.button() == QtCore.Qt.RightButton:
                self.catchRequested.emit()
                event.accept()
                return
            self._tablet_down = True
            self._begin_point(pos.x(), pos.y(), pressure, tx, ty, is_eraser, "Pen")
            event.accept()
            return
        if etype == QtCore.QEvent.TabletMove:
            if self._tablet_down:
                self._move_point(pos.x(), pos.y(), pressure, tx, ty, is_eraser, "Pen")
            else:
                self.update()
            event.accept()
            return
        if etype == QtCore.QEvent.TabletRelease:
            if self._tablet_down:
                self._tablet_down = False
                self._end_point("Pen")
            event.accept()
            return
        super().tabletEvent(event)

    def mousePressEvent(self, event: QtGui.QMouseEvent) -> None:
        if self._tablet_down:
            return
        if event.button() == QtCore.Qt.RightButton:
            self.catchRequested.emit()
            event.accept()
            return
        if event.button() != QtCore.Qt.LeftButton:
            super().mousePressEvent(event)
            return
        pos = event.localPos()
        self._mouse_down = True
        self._begin_point(pos.x(), pos.y(), 0.56, 0.0, 0.0, False, "Mouse")
        event.accept()

    def mouseMoveEvent(self, event: QtGui.QMouseEvent) -> None:
        pos = event.localPos()
        self._hover_pos = pos
        if self._tablet_down:
            return
        if self._mouse_down:
            p = self._synthetic_mouse_pressure(pos.x(), pos.y())
            self._move_point(pos.x(), pos.y(), p, 0.0, 0.0, False, "Mouse")
            event.accept()
            return
        if self.eraser_mode:
            self.update()

    def mouseReleaseEvent(self, event: QtGui.QMouseEvent) -> None:
        if self._tablet_down:
            return
        if event.button() == QtCore.Qt.LeftButton and self._mouse_down:
            self._mouse_down = False
            self._end_point("Mouse")
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def leaveEvent(self, event: QtCore.QEvent) -> None:
        self._hover_pos = None
        self.update()
        super().leaveEvent(event)

    def _paint_background(self, painter: QtGui.QPainter, rect: QtCore.QRect, *, for_export: bool = False) -> None:
        painter.fillRect(rect, _qcolor(self.theme.bg_page))
        if self.mode == "screen" and self._backdrop_pixmap is not None and not self._backdrop_pixmap.isNull():
            scaled = self._backdrop_pixmap.scaled(
                rect.size(),
                QtCore.Qt.KeepAspectRatioByExpanding,
                QtCore.Qt.SmoothTransformation,
            )
            painter.drawPixmap(rect.topLeft(), scaled)
            # Subtle scrim so handwritten redlines stay crisp
            scrim = _qcolor(self.theme.bg_page, 55 if for_export else 72)
            painter.fillRect(rect, scrim)
            return

        if for_export:
            return

        if self.grid_style == "dot":
            painter.setPen(QtCore.Qt.NoPen)
            painter.setBrush(_qcolor(self.theme.grid_dot))
            step = 26
            for y in range(step, rect.height(), step):
                for x in range(step, rect.width(), step):
                    painter.drawEllipse(QtCore.QPointF(x, y), 1.05, 1.05)
        elif self.grid_style == "lined":
            painter.setPen(QtGui.QPen(_qcolor(self.theme.grid_dot, 170), 1.0))
            step = 34
            for y in range(step, rect.height(), step):
                painter.drawLine(24, y, rect.width() - 24, y)

    def paintEvent(self, event: QtGui.QPaintEvent) -> None:
        painter = QtGui.QPainter(self)
        painter.setRenderHint(QtGui.QPainter.Antialiasing, True)
        rect = self.rect()
        self._paint_background(painter, rect, for_export=False)

        # Gentle placeholder watermark when canvas is empty
        if self.mode != "fidget" and not self.strokes and self._active_stroke is None and self.mode != "screen":
            painter.setPen(_qcolor(self.theme.text_muted, 145))
            font = QtGui.QFont("Noto Serif CJK SC", 13)
            font.setItalic(True)
            painter.setFont(font)
            hint = (
                "把卡住脑子的东西随便涂出来 — 哪怕只写两个字或画一团乱线，按 Enter 让 AI 拆成 2 分钟第一步"
                if self.mode == "start"
                else "随便写、随便画、不必工整 — 按 Enter 交给 AI 接住停泊，安心回到主线"
            )
            painter.drawText(rect.adjusted(48, 0, -48, 0), QtCore.Qt.AlignCenter | QtCore.Qt.TextWordWrap, hint)
        elif self.mode == "fidget" and not self._fidget_strokes and self._active_fidget is None:
            painter.setPen(_qcolor(self.theme.text_muted, 145))
            font = QtGui.QFont("Noto Serif CJK SC", 13)
            font.setItalic(True)
            painter.setFont(font)
            painter.drawText(
                rect.adjusted(48, 0, -48, 0),
                QtCore.Qt.AlignCenter | QtCore.Qt.TextWordWrap,
                "🌊 动觉解压锚 — 等待编译或 AI 生成时在这里随意画线，墨迹会自动消散，双手不摸手机",
            )

        if self.mode == "fidget":
            now = time.monotonic()
            fade = max(1.2, float(self.fidget_fade_s))
            all_fs = list(self._fidget_strokes)
            if self._active_fidget is not None:
                all_fs.append(self._active_fidget)
            for fs in all_fs:
                age = max(0.0, now - fs.created_at)
                alpha = int(235 * max(0.0, 1.0 - (age / fade) ** 1.4))
                if alpha <= 4:
                    continue
                col = _qcolor(self.theme.fidget_glow, alpha)
                _draw_stroke(painter, Stroke(points=fs.points, base_width=4.0), col)
            for rp in self._ripples:
                age = max(0.0, now - rp.created_at)
                frac = min(1.0, age / 1.15)
                alpha = int(140 * (1.0 - frac))
                if alpha <= 2:
                    continue
                rad = 6.0 + rp.max_radius * (1.0 - (1.0 - frac) ** 2)
                painter.setPen(QtGui.QPen(_qcolor(self.theme.fidget_glow, alpha), 1.4))
                painter.setBrush(QtCore.Qt.NoBrush)
                painter.drawEllipse(QtCore.QPointF(rp.x, rp.y), rad, rad)
        else:
            if self._cache_dirty or self._cache_pixmap is None:
                self._rebuild_cache()
            if self._cache_pixmap is not None:
                painter.drawPixmap(0, 0, self._cache_pixmap)
            if self._active_stroke is not None:
                _draw_stroke(painter, self._active_stroke, self._stroke_color(self._active_stroke.color_role))

        if self.eraser_mode and self._hover_pos is not None:
            painter.setPen(QtGui.QPen(_qcolor(self.theme.accent_brass, 200), 1.2, QtCore.Qt.DashLine))
            painter.setBrush(QtCore.Qt.NoBrush)
            painter.drawEllipse(self._hover_pos, 16.0, 16.0)

        painter.end()

    def export_png(self, out_path: str | Path) -> Path:
        """Render strokes onto a clean high-contrast archival background for archiving & VLM OCR."""
        target = Path(out_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        w = max(640, self.width())
        h = max(380, self.height())
        img = QtGui.QImage(w, h, QtGui.QImage.Format_ARGB32)
        img.fill(_qcolor(self.theme.bg_page))
        painter = QtGui.QPainter(img)
        painter.setRenderHint(QtGui.QPainter.Antialiasing, True)
        self._paint_background(painter, QtCore.QRect(0, 0, w, h), for_export=True)
        for s in self.strokes:
            _draw_stroke(painter, s, self._stroke_color(s.color_role))
        painter.end()
        img.save(str(target), "PNG")
        return target


class SlashTaskBanner(QtWidgets.QWidget):
    """Single-task focus bar that responds to a physical horizontal pen slash for dopamine completion."""

    taskSlashed = QtCore.pyqtSignal(float)  # peak_pressure
    nextRequested = QtCore.pyqtSignal()

    def __init__(self, theme: Theme = PAPER_THEME, parent: QtWidgets.QWidget | None = None):
        super().__init__(parent)
        self.setFixedHeight(52)
        self.setAttribute(QtCore.Qt.WA_TabletTracking, True)
        self.setMouseTracking(True)
        self.setCursor(QtCore.Qt.PointingHandCursor)

        self.theme = theme
        self.task_title = "暂无焦点任务 — 在下方随便写下第一件 2 分钟小事"
        self.task_badge = "FOCUS"
        self.has_real_task = False

        self._tablet_down = False
        self._mouse_down = False
        self._slash_stroke: Stroke | None = None
        self._celebrate_until = 0.0
        self._particles: list[tuple[float, float, float, float]] = []  # x, y, vx, vy
        self._next_btn_rect = QtCore.QRect()

        self._anim = QtCore.QTimer(self)
        self._anim.setInterval(20)
        self._anim.timeout.connect(self._tick_celebrate)

    def set_theme(self, theme: Theme) -> None:
        self.theme = theme
        self.update()

    def set_task(self, title: str, *, badge: str = "唯一焦点", has_real_task: bool = True) -> None:
        self.task_title = (title or "").strip() or "暂无焦点任务 — 随手写下 2 分钟第一步"
        self.task_badge = badge
        self.has_real_task = has_real_task
        self.update()

    def _trigger_celebration(self, peak_pressure: float) -> None:
        self._celebrate_until = time.monotonic() + 0.65
        cx = self.width() * 0.5
        cy = self.height() * 0.5
        self._particles = [
            (
                cx + random.uniform(-self.width() * 0.3, self.width() * 0.3),
                cy + random.uniform(-6, 6),
                random.uniform(-160, 160),
                random.uniform(-90, 90),
            )
            for _ in range(22)
        ]
        if not self._anim.isActive():
            self._anim.start()
        self.taskSlashed.emit(peak_pressure)

    def _tick_celebrate(self) -> None:
        if time.monotonic() >= self._celebrate_until:
            self._particles.clear()
            self._anim.stop()
            self.update()
            return
        dt = 0.02
        self._particles = [(x + vx * dt, y + vy * dt, vx * 0.94, vy * 0.94 + 140 * dt) for x, y, vx, vy in self._particles]
        self.update()

    def _begin_slash(self, x: float, y: float, pressure: float) -> None:
        if self._next_btn_rect.contains(int(x), int(y)):
            self.nextRequested.emit()
            return
        self._slash_stroke = Stroke(
            points=[StrokePoint(x=x, y=y, pressure=pressure, t=time.monotonic())],
            color_role="redline",
            base_width=4.2,
        )
        self.update()

    def _move_slash(self, x: float, y: float, pressure: float) -> None:
        if self._slash_stroke is None:
            return
        self._slash_stroke.points.append(StrokePoint(x=x, y=y, pressure=pressure, t=time.monotonic()))
        self.update()

    def _end_slash(self) -> None:
        if self._slash_stroke is None:
            return
        stroke = self._slash_stroke
        self._slash_stroke = None
        is_slash, peak_p = detect_slash_gesture(stroke, float(self.width()), float(self.height()))
        if is_slash and self.has_real_task:
            self._trigger_celebration(peak_p)
        self.update()

    def tabletEvent(self, event: QtGui.QTabletEvent) -> None:
        pos = event.posF()
        p = max(0.2, min(1.0, float(event.pressure())))
        if event.type() == QtCore.QEvent.TabletPress:
            self._tablet_down = True
            self._begin_slash(pos.x(), pos.y(), p)
            event.accept()
            return
        if event.type() == QtCore.QEvent.TabletMove and self._tablet_down:
            self._move_slash(pos.x(), pos.y(), p)
            event.accept()
            return
        if event.type() == QtCore.QEvent.TabletRelease and self._tablet_down:
            self._tablet_down = False
            self._end_slash()
            event.accept()
            return
        super().tabletEvent(event)

    def mousePressEvent(self, event: QtGui.QMouseEvent) -> None:
        if self._tablet_down or event.button() != QtCore.Qt.LeftButton:
            return
        self._mouse_down = True
        self._begin_slash(event.localPos().x(), event.localPos().y(), 0.72)

    def mouseMoveEvent(self, event: QtGui.QMouseEvent) -> None:
        if self._tablet_down or not self._mouse_down:
            return
        self._move_slash(event.localPos().x(), event.localPos().y(), 0.72)

    def mouseReleaseEvent(self, event: QtGui.QMouseEvent) -> None:
        if self._tablet_down or not self._mouse_down:
            return
        self._mouse_down = False
        self._end_slash()

    def paintEvent(self, event: QtGui.QPaintEvent) -> None:
        painter = QtGui.QPainter(self)
        painter.setRenderHint(QtGui.QPainter.Antialiasing, True)
        r = self.rect()

        celebrating = time.monotonic() < self._celebrate_until
        bg = _qcolor(self.theme.win_sage, 36) if celebrating else _qcolor(self.theme.bg_card)
        painter.fillRect(r, bg)
        painter.setPen(QtGui.QPen(_qcolor(self.theme.border_hairline), 1.0))
        painter.drawLine(0, r.height() - 1, r.width(), r.height() - 1)

        # Left accent bar
        bar_col = _qcolor(self.theme.win_sage if celebrating else self.theme.accent_brass)
        painter.fillRect(QtCore.QRect(0, 0, 4, r.height()), bar_col)

        # Badge pill
        badge_rect = QtCore.QRect(16, 14, 72, 24)
        painter.setPen(QtGui.QPen(bar_col, 1.0))
        painter.setBrush(_qcolor(self.theme.bg_panel))
        painter.drawRect(badge_rect)
        mono = QtGui.QFont("JetBrains Mono", 8)
        mono.setBold(True)
        painter.setFont(mono)
        painter.setPen(bar_col)
        painter.drawText(badge_rect, QtCore.Qt.AlignCenter, "✓ DONE" if celebrating else self.task_badge)

        # Next button on right
        self._next_btn_rect = QtCore.QRect(r.width() - 88, 12, 72, 28)
        painter.setPen(QtGui.QPen(_qcolor(self.theme.border_hairline), 1.0))
        painter.setBrush(_qcolor(self.theme.bg_panel))
        painter.drawRect(self._next_btn_rect)
        painter.setPen(_qcolor(self.theme.text_secondary))
        painter.setFont(QtGui.QFont("JetBrains Mono", 8))
        painter.drawText(self._next_btn_rect, QtCore.Qt.AlignCenter, "↻ 换一条")

        # Main single task title
        text_rect = QtCore.QRect(102, 6, max(120, r.width() - 290), r.height() - 12)
        title_font = QtGui.QFont("Noto Serif CJK SC", 11)
        title_font.setBold(True)
        if celebrating:
            title_font.setStrikeOut(True)
        painter.setFont(title_font)
        painter.setPen(_qcolor(self.theme.win_sage if celebrating else self.theme.text_primary))
        elided = QtGui.QFontMetrics(title_font).elidedText(self.task_title, QtCore.Qt.ElideRight, text_rect.width())
        painter.drawText(text_rect, QtCore.Qt.AlignVCenter | QtCore.Qt.AlignLeft, elided)

        # Right subtle slash hint
        hint_rect = QtCore.QRect(r.width() - 196, 6, 100, r.height() - 12)
        painter.setFont(QtGui.QFont("JetBrains Mono", 8))
        painter.setPen(_qcolor(self.theme.text_muted))
        painter.drawText(hint_rect, QtCore.Qt.AlignVCenter | QtCore.Qt.AlignRight, "⚔ 横划完成")

        # Active slash stroke
        if self._slash_stroke is not None:
            _draw_stroke(painter, self._slash_stroke, _qcolor(self.theme.ink_redline, 225))

        # Dopamine particle burst
        if self._particles:
            painter.setPen(QtCore.Qt.NoPen)
            for idx, (px, py, _, _) in enumerate(self._particles):
                col = _qcolor(self.theme.win_sage if idx % 2 == 0 else self.theme.accent_brass, 220)
                painter.setBrush(col)
                painter.drawEllipse(QtCore.QPointF(px, py), 2.8, 2.8)

        painter.end()
