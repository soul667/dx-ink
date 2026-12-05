"""Dex CLI adapter for DX Ink (`dx i`, `dx ink`, `dx pad`). Zero heavy imports at load time."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys


def _resolve_python() -> str:
    env_py = os.environ.get("DX_INK_PYTHON", "").strip()
    if env_py and Path(env_py).is_file():
        return env_py
    for cfg_path in (
        Path.home() / ".config/dx-ink/runtime.json",
        Path.home() / ".config/dx-note/runtime.json",
        Path.home() / ".config/dx-todo/runtime.json",
        Path.home() / ".config/dx-voice/runtime.json",
    ):
        try:
            candidate = json.loads(cfg_path.read_text(encoding="utf-8")).get("python", "")
            if candidate and Path(candidate).is_file():
                return candidate
        except (OSError, ValueError):
            pass
    voice_venv = Path.home() / ".local/share/dx-voice/venv/bin/python"
    if voice_venv.is_file():
        return str(voice_venv)
    return sys.executable or "/usr/bin/python3"


def register_cli(subparsers) -> None:
    """Register `dx i`, `dx ink`, and `dx pad` entrypoints."""
    specs = (
        (
            "i",
            "toggle",
            "DX Ink shortcut: toggle ADHD handwriting & thought-parking pad (Super+Shift+I)",
        ),
        (
            "ink",
            "status",
            "DX Ink: ADHD-first AI drawing tablet pad (park / start / fidget / screen / inbox / wait / tui)",
        ),
        (
            "pad",
            "toggle",
            "Alias for `dx i` — toggle DX Ink handwriting pad immediately",
        ),
    )
    for name, default_cmd, help_text in specs:
        parser = subparsers.add_parser(name, help=help_text, description=help_text)
        parser.add_argument("ink_args", nargs=argparse.REMAINDER)
        parser.set_defaults(extension_handler=execute, ink_default=default_cmd)


def execute(args) -> int:
    canonical_src = Path.home() / "project/dx-ink/src"
    source = canonical_src if canonical_src.is_dir() else (Path(__file__).resolve().parent / "src")
    python = _resolve_python()
    env = dict(os.environ)
    env["PYTHONPATH"] = str(source) + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    cmd_args = list(getattr(args, "ink_args", []) or []) or [getattr(args, "ink_default", "toggle")]
    return subprocess.run([python, "-m", "dx_ink.cli", *cmd_args], env=env).returncode
