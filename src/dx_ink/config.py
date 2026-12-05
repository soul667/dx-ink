"""Configuration, private paths, and AI endpoint resolution for DX Ink."""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

DEFAULT_CONFIG: dict[str, Any] = {
    "overlay_mode": True,       # True = seamless zero-window transparent screen ink; False = classic board
    "default_ink": "redline",   # redline | ink (high-contrast haloed ink over any app)
    "auto_catch_enabled": True,
    "auto_catch_seconds": 1.5,  # auto-catch & dissolve after 1.5s pen lift
    "context_padding_px": 150,  # screen context crop margin around strokes
    "theme": "paper",           # paper | obsidian (used by classic board mode)
    "grid": "dot",              # dot | lined | blank
    "sound_enabled": True,
    "auto_sync_note": True,
    "auto_sync_todo": True,
    "drift_hours": 48,          # guilt-free auto-archive after 48h
    "window_width": 980,
    "window_height": 640,
    "window_opacity": 0.97,
    "always_on_top": True,
    "fidget_fade_seconds": 4.2,
    "ai_enabled": True,
    "ai_base_url": "http://127.0.0.1:8317/v1",
    "ai_model": "gpt-6-sol",
    "ai_timeout_s": 30,
    "hotkey": "<Super><Shift>i",
}


def ensure_private_dir(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    try:
        path.chmod(0o700)
    except OSError:
        pass
    return path


def write_private_file(path: Path, text: str) -> Path:
    ensure_private_dir(path.parent)
    path.write_text(text, encoding="utf-8")
    try:
        path.chmod(0o600)
    except OSError:
        pass
    return path


def get_config_dir() -> Path:
    override = os.environ.get("DX_INK_CONFIG_DIR", "").strip()
    return ensure_private_dir(Path(override).expanduser() if override else Path.home() / ".config/dx-ink")


def get_state_dir() -> Path:
    override = os.environ.get("DX_INK_STATE_DIR", "").strip()
    return ensure_private_dir(Path(override).expanduser() if override else Path.home() / ".local/state/dx-ink")


def get_cache_dir() -> Path:
    override = os.environ.get("DX_INK_CACHE_DIR", "").strip()
    return ensure_private_dir(Path(override).expanduser() if override else Path.home() / ".cache/dx-ink")


def get_pages_dir(state_dir: Path | None = None) -> Path:
    return ensure_private_dir((state_dir or get_state_dir()) / "pages")


def config_path() -> Path:
    return get_config_dir() / "config.json"


def load_config() -> dict[str, Any]:
    cfg = dict(DEFAULT_CONFIG)
    p = config_path()
    if p.is_file():
        try:
            raw = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                cfg.update(raw)
        except (OSError, ValueError):
            pass
    if os.environ.get("DX_INK_API_BASE"):
        cfg["ai_base_url"] = os.environ["DX_INK_API_BASE"].strip()
    if os.environ.get("DX_INK_MODEL"):
        cfg["ai_model"] = os.environ["DX_INK_MODEL"].strip()
    return cfg


def save_config(cfg: dict[str, Any]) -> Path:
    merged = dict(DEFAULT_CONFIG)
    merged.update(cfg)
    return write_private_file(config_path(), json.dumps(merged, ensure_ascii=False, indent=2) + "\n")


def resolve_api_key(cfg: dict[str, Any] | None = None) -> str:
    """Resolve OpenAI-compatible API key from env, config, or local DX AIProxy auth."""
    for env_name in ("DX_INK_API_KEY", "OPENAI_API_KEY"):
        val = os.environ.get(env_name, "").strip()
        if val:
            return val
    if cfg and str(cfg.get("ai_api_key", "")).strip():
        return str(cfg["ai_api_key"]).strip()
    # Local DX AIProxy (CLIProxyAPI) token
    cpa_auth = Path.home() / ".codex/cpa-local-auth.json"
    if cpa_auth.is_file():
        try:
            data = json.loads(cpa_auth.read_text(encoding="utf-8"))
            for key_field in ("OPENAI_API_KEY", "api_key", "key"):
                v = str(data.get(key_field, "")).strip()
                if v:
                    return v
        except (OSError, ValueError):
            pass
    # Fallback: read from ~/cliproxyapi/config.yaml first api-keys item if present
    cpa_cfg = Path.home() / "cliproxyapi/config.yaml"
    if cpa_cfg.is_file():
        try:
            in_keys = False
            for line in cpa_cfg.read_text(encoding="utf-8").splitlines():
                stripped = line.strip()
                if stripped.startswith("api-keys:"):
                    in_keys = True
                    continue
                if in_keys:
                    if stripped.startswith("- "):
                        return stripped[2:].strip().strip("'\"")
                    if stripped and not stripped.startswith("#"):
                        break
        except OSError:
            pass
    return ""
