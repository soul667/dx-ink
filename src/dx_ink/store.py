"""SQLite + FTS5 local persistence for DX Ink pages, parked blind-box items, and dopamine wins."""
from __future__ import annotations

from datetime import datetime
import json
from pathlib import Path
import sqlite3
import time
from typing import Any
import uuid

from .config import ensure_private_dir


SCHEMA_SQL = """
PRAGMA journal_mode=WAL;
PRAGMA synchronous=NORMAL;

CREATE TABLE IF NOT EXISTS pages (
    id TEXT PRIMARY KEY,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    mode TEXT NOT NULL DEFAULT 'park',
    workspace_root TEXT NOT NULL DEFAULT '',
    workspace_name TEXT NOT NULL DEFAULT '',
    png_path TEXT NOT NULL DEFAULT '',
    strokes_json TEXT NOT NULL DEFAULT '[]',
    kinematics_json TEXT NOT NULL DEFAULT '{}',
    transcript TEXT NOT NULL DEFAULT '',
    mood_state TEXT NOT NULL DEFAULT 'calm',
    one_tiny_step TEXT NOT NULL DEFAULT '',
    ai_reply TEXT NOT NULL DEFAULT '',
    ai_status TEXT NOT NULL DEFAULT 'pending',
    synced_note INTEGER NOT NULL DEFAULT 0,
    synced_todo INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS parked_items (
    id TEXT PRIMARY KEY,
    page_id TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL,
    kind TEXT NOT NULL DEFAULT 'note',
    text TEXT NOT NULL,
    answer TEXT NOT NULL DEFAULT '',
    workspace_root TEXT NOT NULL DEFAULT '',
    workspace_name TEXT NOT NULL DEFAULT '',
    state TEXT NOT NULL DEFAULT 'inbox',
    done_at REAL
);

CREATE TABLE IF NOT EXISTS wins (
    id TEXT PRIMARY KEY,
    created_at REAL NOT NULL,
    title TEXT NOT NULL,
    source TEXT NOT NULL DEFAULT 'slash',
    todo_id TEXT NOT NULL DEFAULT '',
    workspace_name TEXT NOT NULL DEFAULT '',
    pressure_peak REAL NOT NULL DEFAULT 0.6
);

CREATE VIRTUAL TABLE IF NOT EXISTS pages_fts USING fts5(
    page_id UNINDEXED,
    workspace_name,
    transcript,
    one_tiny_step,
    ai_reply
);

CREATE INDEX IF NOT EXISTS idx_pages_created ON pages(created_at DESC);
CREATE INDEX IF NOT EXISTS idx_parked_state ON parked_items(state, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_wins_created ON wins(created_at DESC);
"""


def _short_id(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:6]}"


class InkStore:
    """Thread-safe SQLite + FTS5 store for handwritten pages, parked items, and dopamine wins."""

    def __init__(self, db_path: Path):
        self.db_path = Path(db_path)
        ensure_private_dir(self.db_path.parent)
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        con = sqlite3.connect(str(self.db_path), timeout=5.0)
        con.row_factory = sqlite3.Row
        return con

    def _init_db(self) -> None:
        with self._connect() as con:
            con.executescript(SCHEMA_SQL)

    def create_page(
        self,
        *,
        mode: str,
        workspace_root: str = "",
        workspace_name: str = "",
        png_path: str = "",
        strokes_data: list[dict[str, Any]] | None = None,
        kinematics: dict[str, Any] | None = None,
        mood_state: str = "calm",
        ai_status: str = "pending",
        transcript: str = "",
        one_tiny_step: str = "",
        ai_reply: str = "",
    ) -> dict[str, Any]:
        now = time.time()
        page_id = _short_id("ink")
        with self._connect() as con:
            con.execute(
                """
                INSERT INTO pages (
                    id, created_at, updated_at, mode, workspace_root, workspace_name,
                    png_path, strokes_json, kinematics_json, transcript, mood_state,
                    one_tiny_step, ai_reply, ai_status
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    page_id,
                    now,
                    now,
                    mode,
                    workspace_root,
                    workspace_name,
                    png_path,
                    json.dumps(strokes_data or [], ensure_ascii=False),
                    json.dumps(kinematics or {}, ensure_ascii=False),
                    transcript,
                    mood_state,
                    one_tiny_step,
                    ai_reply,
                    ai_status,
                ),
            )
            con.execute(
                "INSERT INTO pages_fts (page_id, workspace_name, transcript, one_tiny_step, ai_reply) VALUES (?, ?, ?, ?, ?)",
                (page_id, workspace_name, transcript, one_tiny_step, ai_reply),
            )
        return self.get_page(page_id) or {"id": page_id}

    def update_page_ai(
        self,
        page_id: str,
        *,
        transcript: str,
        mood_state: str,
        one_tiny_step: str,
        ai_reply: str,
        ai_status: str = "done",
        synced_note: bool = False,
        synced_todo: bool = False,
        parked_items: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any] | None:
        now = time.time()
        page = self.get_page(page_id)
        if not page:
            return None
        with self._connect() as con:
            con.execute(
                """
                UPDATE pages
                SET updated_at = ?, transcript = ?, mood_state = ?, one_tiny_step = ?,
                    ai_reply = ?, ai_status = ?, synced_note = ?, synced_todo = ?
                WHERE id = ?
                """,
                (
                    now,
                    transcript,
                    mood_state,
                    one_tiny_step,
                    ai_reply,
                    ai_status,
                    1 if synced_note else 0,
                    1 if synced_todo else 0,
                    page_id,
                ),
            )
            con.execute("DELETE FROM pages_fts WHERE page_id = ?", (page_id,))
            con.execute(
                "INSERT INTO pages_fts (page_id, workspace_name, transcript, one_tiny_step, ai_reply) VALUES (?, ?, ?, ?, ?)",
                (page_id, page.get("workspace_name", ""), transcript, one_tiny_step, ai_reply),
            )
            for item in parked_items or []:
                text = str(item.get("text", "")).strip()
                if not text:
                    continue
                kind = str(item.get("kind", "note")).strip().lower()
                if kind not in ("todo", "note", "lookup"):
                    kind = "note"
                answer = str(item.get("answer", "")).strip()
                con.execute(
                    """
                    INSERT INTO parked_items (
                        id, page_id, created_at, kind, text, answer,
                        workspace_root, workspace_name, state
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'inbox')
                    """,
                    (
                        _short_id("pk"),
                        page_id,
                        now,
                        kind,
                        text,
                        answer,
                        page.get("workspace_root", ""),
                        page.get("workspace_name", ""),
                    ),
                )
        return self.get_page(page_id)

    def get_page(self, page_id: str) -> dict[str, Any] | None:
        with self._connect() as con:
            row = con.execute("SELECT * FROM pages WHERE id = ? OR id LIKE ? LIMIT 1", (page_id, f"%{page_id}%")).fetchone()
            return dict(row) if row else None

    def list_pages(self, limit: int = 30) -> list[dict[str, Any]]:
        with self._connect() as con:
            rows = con.execute("SELECT * FROM pages ORDER BY created_at DESC LIMIT ?", (limit,)).fetchall()
            return [dict(r) for r in rows]

    def search_pages(self, query: str, limit: int = 20) -> list[dict[str, Any]]:
        q = (query or "").strip()
        if not q:
            return self.list_pages(limit=limit)
        with self._connect() as con:
            try:
                rows = con.execute(
                    """
                    SELECT p.* FROM pages_fts f
                    JOIN pages p ON p.id = f.page_id
                    WHERE pages_fts MATCH ?
                    ORDER BY p.created_at DESC
                    LIMIT ?
                    """,
                    (q, limit),
                ).fetchall()
                if rows:
                    return [dict(r) for r in rows]
            except sqlite3.Error:
                pass
            like = f"%{q}%"
            rows = con.execute(
                """
                SELECT * FROM pages
                WHERE transcript LIKE ? OR one_tiny_step LIKE ? OR ai_reply LIKE ? OR workspace_name LIKE ?
                ORDER BY created_at DESC LIMIT ?
                """,
                (like, like, like, like, limit),
            ).fetchall()
            return [dict(r) for r in rows]

    def add_parked_item(
        self,
        *,
        text: str,
        kind: str = "note",
        answer: str = "",
        page_id: str = "",
        workspace_root: str = "",
        workspace_name: str = "",
    ) -> dict[str, Any]:
        now = time.time()
        item_id = _short_id("pk")
        with self._connect() as con:
            con.execute(
                """
                INSERT INTO parked_items (
                    id, page_id, created_at, kind, text, answer,
                    workspace_root, workspace_name, state
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'inbox')
                """,
                (item_id, page_id, now, kind, text.strip(), answer.strip(), workspace_root, workspace_name),
            )
            row = con.execute("SELECT * FROM parked_items WHERE id = ?", (item_id,)).fetchone()
            return dict(row)

    def drift_old_items(self, drift_hours: float = 48.0) -> int:
        """Guilt-free auto-archive: gently drift untouched inbox items older than drift_hours."""
        if drift_hours <= 0:
            return 0
        cutoff = time.time() - drift_hours * 3600.0
        with self._connect() as con:
            cur = con.execute(
                "UPDATE parked_items SET state = 'drifted' WHERE state = 'inbox' AND created_at < ?",
                (cutoff,),
            )
            return int(cur.rowcount or 0)

    def list_parked(self, *, include_all: bool = False, limit: int = 50) -> list[dict[str, Any]]:
        with self._connect() as con:
            if include_all:
                rows = con.execute(
                    "SELECT * FROM parked_items ORDER BY created_at DESC LIMIT ?",
                    (limit,),
                ).fetchall()
            else:
                rows = con.execute(
                    "SELECT * FROM parked_items WHERE state = 'inbox' ORDER BY created_at DESC LIMIT ?",
                    (limit,),
                ).fetchall()
            return [dict(r) for r in rows]

    def set_parked_state(self, item_id: str, state: str = "done") -> dict[str, Any] | None:
        now = time.time()
        with self._connect() as con:
            row = con.execute(
                "SELECT * FROM parked_items WHERE id = ? OR id LIKE ? LIMIT 1",
                (item_id, f"%{item_id}%"),
            ).fetchone()
            if not row:
                return None
            con.execute(
                "UPDATE parked_items SET state = ?, done_at = ? WHERE id = ?",
                (state, now if state == "done" else None, row["id"]),
            )
            updated = con.execute("SELECT * FROM parked_items WHERE id = ?", (row["id"],)).fetchone()
            return dict(updated) if updated else None

    def record_win(
        self,
        title: str,
        *,
        source: str = "slash",
        todo_id: str = "",
        workspace_name: str = "",
        pressure_peak: float = 0.65,
    ) -> dict[str, Any]:
        now = time.time()
        win_id = _short_id("win")
        with self._connect() as con:
            con.execute(
                """
                INSERT INTO wins (id, created_at, title, source, todo_id, workspace_name, pressure_peak)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (win_id, now, title.strip(), source, todo_id, workspace_name, float(pressure_peak)),
            )
            row = con.execute("SELECT * FROM wins WHERE id = ?", (win_id,)).fetchone()
            return dict(row)

    def list_wins(self, *, today_only: bool = True, limit: int = 50) -> list[dict[str, Any]]:
        with self._connect() as con:
            if today_only:
                now_dt = datetime.now()
                start_of_day = datetime(now_dt.year, now_dt.month, now_dt.day).timestamp()
                rows = con.execute(
                    "SELECT * FROM wins WHERE created_at >= ? ORDER BY created_at DESC LIMIT ?",
                    (start_of_day, limit),
                ).fetchall()
            else:
                rows = con.execute(
                    "SELECT * FROM wins ORDER BY created_at DESC LIMIT ?",
                    (limit,),
                ).fetchall()
            return [dict(r) for r in rows]

    def stats(self) -> dict[str, int]:
        now_dt = datetime.now()
        start_of_day = datetime(now_dt.year, now_dt.month, now_dt.day).timestamp()
        with self._connect() as con:
            pages_total = con.execute("SELECT COUNT(*) FROM pages").fetchone()[0]
            pages_today = con.execute("SELECT COUNT(*) FROM pages WHERE created_at >= ?", (start_of_day,)).fetchone()[0]
            inbox_count = con.execute("SELECT COUNT(*) FROM parked_items WHERE state = 'inbox'").fetchone()[0]
            drifted_count = con.execute("SELECT COUNT(*) FROM parked_items WHERE state = 'drifted'").fetchone()[0]
            wins_today = con.execute("SELECT COUNT(*) FROM wins WHERE created_at >= ?", (start_of_day,)).fetchone()[0]
            wins_total = con.execute("SELECT COUNT(*) FROM wins").fetchone()[0]
        return {
            "pages_total": int(pages_total),
            "pages_today": int(pages_today),
            "inbox_count": int(inbox_count),
            "drifted_count": int(drifted_count),
            "wins_today": int(wins_today),
            "wins_total": int(wins_total),
        }
