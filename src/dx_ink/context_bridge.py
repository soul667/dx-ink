"""Zero-mutation read-only bridge to DX Voice & DX Todo, plus safe CLI sync to DX Note/Todo."""
from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess


@dataclass
class ActiveFocus:
    workspace_root: str = ""
    workspace_name: str = ""
    git_branch: str = ""
    todo_id: str = ""
    todo_title: str = ""
    todo_state: str = ""
    source: str = ""  # "dx-todo" | "dx-ink" | "empty"


def _connect_ro(db_path: Path) -> sqlite3.Connection | None:
    if not db_path.is_file():
        return None
    try:
        con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=0.6)
        con.row_factory = sqlite3.Row
        return con
    except sqlite3.Error:
        return None


class ContextBridge:
    """Connects DX Ink cleanly to the local DX ecosystem without mutating foreign SQLite DBs."""

    def __init__(
        self,
        *,
        voice_dir: Path | None = None,
        todo_dir: Path | None = None,
    ):
        self.voice_dir = voice_dir or (Path.home() / ".local/state/dx-voice")
        self.todo_dir = todo_dir or (Path.home() / ".local/state/dx-todo")

    def latest_workspace(self, cwd: str = "") -> tuple[str, str, str]:
        """Return (workspace_root, workspace_name, git_branch) from DX Voice context.db or cwd."""
        con = _connect_ro(self.voice_dir / "context.db")
        if con is not None:
            try:
                if cwd:
                    row = con.execute(
                        "SELECT root, name, git_branch FROM workspaces WHERE ? LIKE root || '%' ORDER BY length(root) DESC LIMIT 1",
                        (cwd,),
                    ).fetchone()
                    if row:
                        return str(row["root"] or ""), str(row["name"] or ""), str(row["git_branch"] or "")
                row = con.execute(
                    "SELECT root, name, git_branch FROM workspaces ORDER BY last_seen DESC LIMIT 1"
                ).fetchone()
                if row:
                    return str(row["root"] or ""), str(row["name"] or ""), str(row["git_branch"] or "")
            except sqlite3.Error:
                pass
            finally:
                con.close()
        fallback = cwd or os.getcwd()
        return fallback, Path(fallback).name or "Workspace", ""

    def pick_single_task(self, *, workspace_root: str = "", offset: int = 0) -> ActiveFocus:
        """Pick ONLY ONE active task from DX Todo (shielding ADHD brains from a 600-item backlog)."""
        ws_root, ws_name, branch = self.latest_workspace(workspace_root)
        focus = ActiveFocus(workspace_root=ws_root, workspace_name=ws_name, git_branch=branch, source="empty")

        con = _connect_ro(self.todo_dir / "todo.db")
        if con is None:
            return focus
        try:
            # Prefer pinned / in_progress / open items for active workspace, falling back to global active
            rows = []
            if ws_root:
                rows = con.execute(
                    """
                    SELECT id, title, state, workspace_root
                    FROM items
                    WHERE state IN ('in_progress', 'open') AND workspace_root = ?
                    ORDER BY pinned DESC, (state = 'in_progress') DESC, updated_at DESC
                    LIMIT 25
                    """,
                    (ws_root,),
                ).fetchall()
            if not rows:
                rows = con.execute(
                    """
                    SELECT id, title, state, workspace_root
                    FROM items
                    WHERE state IN ('in_progress', 'open')
                    ORDER BY pinned DESC, (state = 'in_progress') DESC, updated_at DESC
                    LIMIT 25
                    """
                ).fetchall()
            if rows:
                chosen = rows[offset % len(rows)]
                focus.todo_id = str(chosen["id"] or "")
                focus.todo_title = str(chosen["title"] or "").strip()
                focus.todo_state = str(chosen["state"] or "open")
                focus.source = "dx-todo"
                if not focus.workspace_name and chosen["workspace_root"]:
                    focus.workspace_root = str(chosen["workspace_root"])
                    focus.workspace_name = Path(focus.workspace_root).name
        except sqlite3.Error:
            pass
        finally:
            con.close()
        return focus

    def _dx_bin(self) -> str:
        return shutil.which("dx") or str(Path.home() / ".local/bin/dx")

    def push_note(
        self,
        text: str,
        *,
        workspace_root: str = "",
        image_path: str = "",
        tags: str = "dx-ink,adhd",
    ) -> bool:
        dx = self._dx_bin()
        if not Path(dx).is_file() or not text.strip():
            return False
        body = text.strip()
        if image_path:
            body += f"  (ink: `{Path(image_path).name}`)"
        cmd = [dx, "n", "add", "--tag", tags]
        if workspace_root and Path(workspace_root).is_dir():
            cmd.extend(["--cwd", workspace_root])
        cmd.append(body)
        try:
            res = subprocess.run(cmd, capture_output=True, text=True, timeout=8, check=False)
            return res.returncode == 0
        except (OSError, subprocess.SubprocessError):
            return False

    def push_todo(self, title: str, *, detail: str = "", workspace_root: str = "") -> bool:
        dx = self._dx_bin()
        if not Path(dx).is_file() or not title.strip():
            return False
        cmd = [dx, "td", "add", "--priority", "medium"]
        if detail.strip():
            cmd.extend(["--detail", detail.strip()])
        if workspace_root and Path(workspace_root).is_dir():
            cmd.extend(["--cwd", workspace_root])
        cmd.append(title.strip())
        try:
            res = subprocess.run(cmd, capture_output=True, text=True, timeout=8, check=False)
            return res.returncode == 0
        except (OSError, subprocess.SubprocessError):
            return False

    def complete_todo(self, todo_id: str) -> bool:
        dx = self._dx_bin()
        if not Path(dx).is_file() or not todo_id.strip():
            return False
        try:
            res = subprocess.run([dx, "td", "done", todo_id.strip()], capture_output=True, text=True, timeout=8, check=False)
            return res.returncode == 0
        except (OSError, subprocess.SubprocessError):
            return False
