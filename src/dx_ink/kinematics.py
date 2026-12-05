"""Stroke data model, pen kinematics analysis, and physical slash-gesture detector."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
import math
from typing import Any


@dataclass
class StrokePoint:
    x: float
    y: float
    pressure: float = 0.55
    tilt_x: float = 0.0
    tilt_y: float = 0.0
    t: float = 0.0  # monotonic seconds relative to page start


@dataclass
class Stroke:
    points: list[StrokePoint] = field(default_factory=list)
    color_role: str = "ink"  # "ink" | "redline"
    base_width: float = 3.2

    def to_dict(self) -> dict[str, Any]:
        return {
            "color_role": self.color_role,
            "base_width": round(self.base_width, 2),
            "points": [
                [
                    round(p.x, 1),
                    round(p.y, 1),
                    round(p.pressure, 3),
                    round(p.tilt_x, 1),
                    round(p.tilt_y, 1),
                    round(p.t, 3),
                ]
                for p in self.points
            ],
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Stroke":
        pts: list[StrokePoint] = []
        for row in data.get("points") or []:
            if len(row) >= 2:
                pts.append(
                    StrokePoint(
                        x=float(row[0]),
                        y=float(row[1]),
                        pressure=float(row[2]) if len(row) > 2 else 0.55,
                        tilt_x=float(row[3]) if len(row) > 3 else 0.0,
                        tilt_y=float(row[4]) if len(row) > 4 else 0.0,
                        t=float(row[5]) if len(row) > 5 else 0.0,
                    )
                )
        return cls(
            points=pts,
            color_role=str(data.get("color_role", "ink")),
            base_width=float(data.get("base_width", 3.2)),
        )


@dataclass
class StrokeKinematics:
    stroke_count: int = 0
    point_count: int = 0
    total_length_px: float = 0.0
    duration_s: float = 0.0
    mean_pressure: float = 0.0
    max_pressure: float = 0.0
    mean_speed_px_s: float = 0.0
    sharp_turns: int = 0
    redline_ratio: float = 0.0
    chaos_score: float = 0.0
    suggested_mood: str = "calm"  # calm | spark | scattered | overwhelmed

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def to_prompt_summary(self) -> str:
        return (
            f"strokes={self.stroke_count}, duration={self.duration_s:.1f}s, "
            f"mean_pressure={self.mean_pressure:.2f}, max_pressure={self.max_pressure:.2f}, "
            f"mean_speed={self.mean_speed_px_s:.0f}px/s, sharp_turns={self.sharp_turns}, "
            f"redline_ratio={self.redline_ratio:.2f}, chaos={self.chaos_score:.2f}, "
            f"inferred_state={self.suggested_mood}"
        )


def analyze_strokes(strokes: list[Stroke]) -> StrokeKinematics:
    """Extract behavioral & motor kinematics from raw pen strokes in <1ms."""
    valid = [s for s in strokes if s.points]
    if not valid:
        return StrokeKinematics()

    total_len = 0.0
    pressures: list[float] = []
    times: list[float] = []
    sharp_turns = 0
    redline_strokes = 0
    xs: list[float] = []
    ys: list[float] = []

    for stroke in valid:
        if stroke.color_role == "redline":
            redline_strokes += 1
        pts = stroke.points
        prev_dx: float | None = None
        prev_dy: float | None = None
        for idx, pt in enumerate(pts):
            pressures.append(max(0.0, min(1.0, pt.pressure)))
            times.append(pt.t)
            xs.append(pt.x)
            ys.append(pt.y)
            if idx == 0:
                continue
            dx = pt.x - pts[idx - 1].x
            dy = pt.y - pts[idx - 1].y
            seg = math.hypot(dx, dy)
            total_len += seg
            if seg >= 3.0:
                if prev_dx is not None and prev_dy is not None:
                    prev_mag = math.hypot(prev_dx, prev_dy)
                    if prev_mag >= 3.0:
                        cos_a = max(-1.0, min(1.0, (dx * prev_dx + dy * prev_dy) / (seg * prev_mag)))
                        # Angle > ~105 deg indicates scribble reversal / frantic zig-zag
                        if cos_a < -0.25:
                            sharp_turns += 1
                prev_dx, prev_dy = dx, dy

    duration = max(0.05, (max(times) - min(times)) if len(times) >= 2 else 0.05)
    mean_p = sum(pressures) / max(1, len(pressures))
    max_p = max(pressures) if pressures else 0.0
    mean_speed = total_len / duration
    red_ratio = redline_strokes / len(valid)

    bbox_w = max(1.0, max(xs) - min(xs))
    bbox_h = max(1.0, max(ys) - min(ys))
    bbox_diag = math.hypot(bbox_w, bbox_h)

    # Heuristic chaos score (0..1): high sharp turns per length + heavy pressure + dense overlapping scribbles
    turns_per_1k = sharp_turns / max(0.2, total_len / 1000.0)
    density = total_len / max(80.0, bbox_diag)
    chaos = (
        0.45 * min(1.0, turns_per_1k / 24.0)
        + 0.30 * min(1.0, max(0.0, mean_p - 0.55) / 0.35)
        + 0.25 * min(1.0, max(0.0, density - 4.0) / 14.0)
    )
    chaos = round(max(0.0, min(1.0, chaos)), 3)

    if chaos >= 0.62 or (mean_p >= 0.78 and sharp_turns >= 12):
        mood = "overwhelmed"
    elif len(valid) >= 18 and (total_len / len(valid)) < 48.0:
        mood = "scattered"
    elif mean_speed >= 420.0 or red_ratio >= 0.35:
        mood = "spark"
    else:
        mood = "calm"

    return StrokeKinematics(
        stroke_count=len(valid),
        point_count=len(pressures),
        total_length_px=round(total_len, 1),
        duration_s=round(duration, 2),
        mean_pressure=round(mean_p, 3),
        max_pressure=round(max_p, 3),
        mean_speed_px_s=round(mean_speed, 1),
        sharp_turns=sharp_turns,
        redline_ratio=round(red_ratio, 3),
        chaos_score=chaos,
        suggested_mood=mood,
    )


def detect_slash_gesture(stroke: Stroke, zone_width: float, zone_height: float) -> tuple[bool, float]:
    """Return (is_slash, peak_pressure) if a stroke cleanly slashes across a task banner."""
    pts = stroke.points
    if len(pts) < 4 or zone_width <= 10:
        return False, 0.0
    xs = [p.x for p in pts]
    ys = [p.y for p in pts]
    span_x = max(xs) - min(xs)
    span_y = max(ys) - min(ys)
    net_dx = abs(pts[-1].x - pts[0].x)
    peak_p = max(p.pressure for p in pts)

    # Must cross at least 42% of the banner width predominantly horizontally in one sweep
    if span_x < max(85.0, zone_width * 0.42):
        return False, peak_p
    if net_dx < span_x * 0.72:
        return False, peak_p
    if span_y > max(zone_height * 0.95, span_x * 0.48):
        return False, peak_p
    return True, round(peak_p, 3)
