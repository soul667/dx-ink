"""Procedural lightweight tactile & dopamine audio cues (zero binary assets required)."""
from __future__ import annotations

import math
from pathlib import Path
import shutil
import struct
import subprocess
import wave

from .config import get_cache_dir

SAMPLE_RATE = 24000


def _write_wav(path: Path, samples: list[float]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(SAMPLE_RATE)
        frames = bytearray()
        for s in samples:
            clamped = max(-1.0, min(1.0, s))
            frames.extend(struct.pack("<h", int(clamped * 32767)))
        wf.writeframes(bytes(frames))


def _tone(freqs: list[tuple[float, float, float, float]], total_s: float) -> list[float]:
    """Synthesize smooth harmonic chimes from (start_s, dur_s, freq_hz, amp)."""
    n = int(SAMPLE_RATE * total_s)
    buf = [0.0] * n
    for start_s, dur_s, freq, amp in freqs:
        i0 = int(start_s * SAMPLE_RATE)
        count = int(dur_s * SAMPLE_RATE)
        for k in range(count):
            idx = i0 + k
            if idx >= n:
                break
            t = k / SAMPLE_RATE
            env = math.sin(math.pi * min(1.0, k / max(1, int(0.012 * SAMPLE_RATE))) * 0.5) if k < int(0.012 * SAMPLE_RATE) else 1.0
            decay = math.exp(-t * (5.2 / max(0.08, dur_s)))
            val = (
                math.sin(2.0 * math.pi * freq * t)
                + 0.25 * math.sin(4.0 * math.pi * freq * t)
            ) * amp * env * decay
            buf[idx] += val
    return buf


def _ensure_sfx_files() -> dict[str, Path]:
    sfx_dir = get_cache_dir() / "sfx"
    paths = {
        "catch": sfx_dir / "catch.wav",
        "slash": sfx_dir / "slash.wav",
        "ready": sfx_dir / "ready.wav",
        "tap": sfx_dir / "tap.wav",
    }
    if not paths["catch"].is_file():
        # Warm marimba two-note interval (C5 -> G5)
        _write_wav(paths["catch"], _tone([(0.0, 0.18, 523.25, 0.28), (0.07, 0.26, 783.99, 0.26)], 0.36))
    if not paths["slash"].is_file():
        # Juicy ascending triad dopamine chord (C5 -> E5 -> G5 -> C6)
        _write_wav(
            paths["slash"],
            _tone(
                [
                    (0.00, 0.16, 523.25, 0.26),
                    (0.05, 0.20, 659.25, 0.26),
                    (0.10, 0.26, 783.99, 0.28),
                    (0.16, 0.42, 1046.50, 0.30),
                ],
                0.62,
            ),
        )
    if not paths["ready"].is_file():
        # Gentle resonant return bell (A5 -> E6)
        _write_wav(paths["ready"], _tone([(0.0, 0.35, 880.0, 0.24), (0.14, 0.50, 1318.5, 0.24)], 0.68))
    if not paths["tap"].is_file():
        # Subtle wooden ink tap
        _write_wav(paths["tap"], _tone([(0.0, 0.05, 340.0, 0.16)], 0.06))
    return paths


def play_sfx(name: str, *, enabled: bool = True) -> bool:
    """Non-blocking sound trigger using system PulseAudio/PipeWire/ALSA player."""
    if not enabled:
        return False
    files = _ensure_sfx_files()
    wav = files.get(name)
    if not wav or not wav.is_file():
        return False
    for player in ("pw-play", "paplay", "aplay"):
        exe = shutil.which(player)
        if exe:
            try:
                subprocess.Popen(
                    [exe, str(wav)],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    start_new_session=True,
                )
                return True
            except OSError:
                continue
    return False
