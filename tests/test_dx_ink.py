"""Unit & headless integration tests for DX Ink."""
from __future__ import annotations

import json
import os
from pathlib import Path
import sqlite3
import time
import wave

import pytest

from dx_ink.ai_client import _extract_json_object, _is_loopback, parse_ink_image
from dx_ink.context_bridge import ContextBridge
from dx_ink.kinematics import Stroke, StrokePoint, analyze_strokes, detect_slash_gesture
from dx_ink.sound import _ensure_sfx_files
from dx_ink.store import InkStore


def test_kinematics_calm_and_overwhelmed():
    # Calm smooth horizontal stroke
    calm_stroke = Stroke(
        points=[StrokePoint(x=20 + i * 10, y=50, pressure=0.45, t=i * 0.03) for i in range(15)],
        color_role="ink",
    )
    k_calm = analyze_strokes([calm_stroke])
    assert k_calm.stroke_count == 1
    assert k_calm.suggested_mood in ("calm", "spark")
    assert k_calm.chaos_score < 0.5

    # Frantic high-pressure zig-zag scribble
    zigzag_pts = []
    for i in range(45):
        zigzag_pts.append(
            StrokePoint(
                x=100 + (i % 2) * 55,
                y=100 + (i % 3) * 8,
                pressure=0.92,
                t=i * 0.015,
            )
        )
    k_over = analyze_strokes([Stroke(points=zigzag_pts, color_role="ink")])
    assert k_over.sharp_turns >= 15
    assert k_over.chaos_score >= 0.62
    assert k_over.suggested_mood == "overwhelmed"


def test_slash_gesture_detector():
    good_slash = Stroke(
        points=[StrokePoint(x=40 + i * 35, y=24 + (i % 2) * 2, pressure=0.82, t=i * 0.01) for i in range(12)]
    )
    ok, peak = detect_slash_gesture(good_slash, zone_width=700, zone_height=52)
    assert ok is True
    assert peak == pytest.approx(0.82, abs=0.01)

    short_tap = Stroke(points=[StrokePoint(x=100 + i * 4, y=24, pressure=0.5, t=i * 0.01) for i in range(5)])
    ok2, _ = detect_slash_gesture(short_tap, zone_width=700, zone_height=52)
    assert ok2 is False


def test_store_pages_fts_parked_drift_and_wins(tmp_path: Path):
    store = InkStore(tmp_path / "ink.db")
    pg = store.create_page(mode="park", workspace_name="demo-repo", mood_state="scattered")
    store.update_page_ai(
        pg["id"],
        transcript="先修 dataloader 内存泄漏，顺便查一下 flash attention 原理",
        mood_state="scattered",
        one_tiny_step="只打开 loader.py 看看 num_workers 参数",
        ai_reply="已接住！接下来 2 分钟只看 num_workers。",
        parked_items=[
            {"kind": "todo", "text": "修复 dataloader 内存泄漏", "answer": ""},
            {"kind": "lookup", "text": "FlashAttention 原理", "answer": "分块在 SRAM 融合 softmax 避免 HBM 反复读写"},
        ],
    )

    hits = store.search_pages("dataloader")
    assert len(hits) == 1
    assert hits[0]["id"] == pg["id"]

    inbox = store.list_parked(include_all=False)
    assert len(inbox) == 2

    # Backdate one item beyond 48h and verify guilt-free auto-drift
    old_ts = time.time() - 50 * 3600
    with sqlite3.connect(str(tmp_path / "ink.db")) as con:
        con.execute("UPDATE parked_items SET created_at = ? WHERE id = ?", (old_ts, inbox[0]["id"]))
    drifted = store.drift_old_items(48.0)
    assert drifted == 1
    assert len(store.list_parked(include_all=False)) == 1
    assert store.stats()["drifted_count"] == 1

    store.record_win("搞定 2 分钟第一步", source="slash", pressure_peak=0.88)
    assert store.stats()["wins_today"] == 1


def test_context_bridge_single_task_shield(tmp_path: Path):
    voice_dir = tmp_path / "voice"
    todo_dir = tmp_path / "todo"
    voice_dir.mkdir()
    todo_dir.mkdir()

    with sqlite3.connect(str(voice_dir / "context.db")) as con:
        con.execute("CREATE TABLE workspaces (root TEXT PRIMARY KEY, name TEXT, git_branch TEXT, last_seen REAL)")
        con.execute("INSERT INTO workspaces VALUES ('/tmp/demo', 'demo', 'main', 1000.0)")

    with sqlite3.connect(str(todo_dir / "todo.db")) as con:
        con.execute(
            "CREATE TABLE items (id TEXT PRIMARY KEY, title TEXT, state TEXT, workspace_root TEXT, pinned INTEGER, updated_at REAL)"
        )
        for i in range(40):
            con.execute(
                "INSERT INTO items VALUES (?, ?, 'open', '/tmp/demo', 0, ?)",
                (f"t-{i:03d}", f"Task {i}", float(i)),
            )
        con.execute(
            "INSERT INTO items VALUES ('t-top', 'Pinned Priority Task', 'in_progress', '/tmp/demo', 1, 999.0)"
        )

    bridge = ContextBridge(voice_dir=voice_dir, todo_dir=todo_dir)
    f0 = bridge.pick_single_task(offset=0)
    f1 = bridge.pick_single_task(offset=1)
    assert f0.workspace_name == "demo"
    assert f0.todo_id == "t-top"
    assert f1.todo_id != f0.todo_id


def test_ai_json_extraction_and_offline_safety(tmp_path: Path):
    fenced = '```json\n{"mood_state":"spark","transcript":"买猫粮","one_tiny_step":"下单"}\n```'
    parsed = _extract_json_object(fenced)
    assert parsed["transcript"] == "买猫粮"
    assert _is_loopback("http://127.0.0.1:8317/v1/chat/completions") is True
    assert _is_loopback("https://api.openai.com/v1/chat/completions") is False

    res = parse_ink_image(tmp_path / "missing.png", cfg={"ai_enabled": True})
    assert res.ok is False
    assert res.error == "image_not_found"


def test_procedural_wav_sfx(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("DX_INK_CACHE_DIR", str(tmp_path / "cache"))
    files = _ensure_sfx_files()
    assert set(files.keys()) == {"catch", "slash", "ready", "tap"}
    for wav_path in files.values():
        assert wav_path.is_file()
        with wave.open(str(wav_path), "rb") as wf:
            assert wf.getnchannels() == 1
            assert wf.getnframes() > 500


def test_headless_pad_preview_render(tmp_path: Path, monkeypatch):
    pytest.importorskip("PyQt5")
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.setenv("DX_INK_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("DX_INK_CONFIG_DIR", str(tmp_path / "cfg"))

    from dx_ink.cli import main

    out_png = tmp_path / "preview.png"
    rc = main(["board", "--render-preview", str(out_png), "--theme", "paper", "--demo"])
    assert rc == 0
    assert out_png.is_file()
    assert out_png.stat().st_size > 5000


def test_overlay_crop_and_headless_render(tmp_path: Path, monkeypatch):
    pytest.importorskip("PyQt5")
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.setenv("DX_INK_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("DX_INK_CONFIG_DIR", str(tmp_path / "cfg"))

    from dx_ink.cli import main
    from dx_ink.overlay import ScreenInkOverlay, compute_crop_rect

    s = Stroke(points=[StrokePoint(300, 200, 0.7), StrokePoint(420, 260, 0.8)])
    cx, cy, cw, ch = compute_crop_rect([s], 1920, 1080, pad_x=150, pad_y=120, min_w=480, min_h=300)
    assert cx == 120
    assert cy == 80
    assert cw >= 480
    assert ch >= 300

    out_png = tmp_path / "overlay.png"
    rc = main(["overlay", "--render-preview", str(out_png), "--demo"])
    assert rc == 0
    assert out_png.is_file()
    assert out_png.stat().st_size > 5000

    # Verify auto-catch countdown sets deadline on stroke release and clears on dismiss
    from PyQt5 import QtWidgets
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(["dx-ink-test"])
    ov = ScreenInkOverlay(InkStore(tmp_path / "state" / "ink.db"), standalone=False)
    ov.auto_catch_enabled = True
    ov.auto_catch_s = 1.5
    ov._begin_point(200, 200, 0.7, 0.0, 0.0, False)
    ov._move_point(260, 220, 0.75, 0.0, 0.0, False)
    ov._end_point()
    assert len(ov.strokes) == 1
    assert ov._idle_deadline > 0.0
    ov.dismiss_immediately()
    assert len(ov.strokes) == 0
    assert ov._idle_deadline == 0.0
    _ = app
