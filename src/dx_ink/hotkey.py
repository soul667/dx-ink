"""GNOME global hotkey (`Super+Shift+I`), systemd user unit, and `dx key` registry sync for DX Ink."""
from __future__ import annotations

import ast
from pathlib import Path
import shutil
import subprocess

MEDIA_KEYS_SCHEMA = "org.gnome.settings-daemon.plugins.media-keys"
KEYBINDING_PATH = "/org/gnome/settings-daemon/plugins/media-keys/custom-keybindings/dx-ink/"
KEYBINDING_SCHEMA = f"{MEDIA_KEYS_SCHEMA}.custom-keybinding:{KEYBINDING_PATH}"
DEFAULT_BINDING = "<Super><Shift>i"


def shortcuts_yml_path() -> Path:
    return Path.home() / ".config/remote-helper/shortcuts.yml"


def toggle_script_path() -> Path:
    return Path.home() / ".local/bin/dx-ink-toggle"


def systemd_service_path() -> Path:
    return Path.home() / ".config/systemd/user/dx-ink.service"


def _gnome_to_human_key(binding: str) -> str:
    s = (binding or "").replace("<Primary>", "Ctrl+").replace("<Control>", "Ctrl+")
    s = s.replace("<Super>", "Super+").replace("<Shift>", "Shift+").replace("<Alt>", "Alt+")
    if "+" in s:
        parts = s.split("+")
        parts[-1] = parts[-1].upper() if len(parts[-1]) == 1 else parts[-1]
        return "+".join(parts)
    return s


def sync_dx_key_registry(binding: str, command: str, remove: bool = False) -> bool:
    """Sync DX Ink's global hotkey into `~/.config/remote-helper/shortcuts.yml` (`dx key`)."""
    yml = shortcuts_yml_path()
    if not yml.is_file():
        return False
    try:
        import yaml

        data = yaml.safe_load(yml.read_text(encoding="utf-8")) or {}
        items = list(data.get("shortcuts") or [])
        filtered = [
            it
            for it in items
            if not (
                isinstance(it, dict)
                and ("dx-ink-toggle" in str(it.get("command", "")) or "dx i toggle" in str(it.get("command", "")))
            )
        ]
        if not remove and binding:
            filtered.append(
                {
                    "keys": [_gnome_to_human_key(binding)],
                    "command": command,
                    "description": "DX Ink ADHD 手写脑洞停机坪与单任务暴划浮窗",
                }
            )
        header_lines = [ln for ln in yml.read_text(encoding="utf-8").splitlines() if ln.startswith("#")]
        body = yaml.safe_dump({"shortcuts": filtered}, allow_unicode=True, sort_keys=False)
        yml.write_text(("\n".join(header_lines) + "\n" if header_lines else "") + body, encoding="utf-8")
        return True
    except Exception:
        return False


def ensure_toggle_script(dx_bin: str = "") -> Path:
    target = toggle_script_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    dx_exec = dx_bin or shutil.which("dx") or str(Path.home() / ".local/bin/dx")
    script = (
        "#!/bin/sh\n"
        'SOCK="${DX_INK_STATE_DIR:-$HOME/.local/state/dx-ink}/daemon.sock"\n'
        'ARG="${1:-toggle}"\n'
        'if [ -S "$SOCK" ] && command -v socat >/dev/null 2>&1; then\n'
        '  if printf \'%s\\n\' "$ARG" | socat - "UNIX-CONNECT:$SOCK" >/dev/null 2>&1; then\n'
        "    exit 0\n"
        "  fi\n"
        "fi\n"
        f'exec "{dx_exec}" i "$ARG"\n'
    )
    target.write_text(script, encoding="utf-8")
    target.chmod(0o755)
    return target


def ensure_systemd_service(python_bin: str, src_dir: Path) -> Path:
    unit = systemd_service_path()
    unit.parent.mkdir(parents=True, exist_ok=True)
    content = (
        "[Unit]\n"
        "Description=DX Ink ADHD Handwriting Pad & Thought Parking Daemon\n"
        "PartOf=graphical-session.target\n"
        "After=graphical-session.target\n\n"
        "[Service]\n"
        "Type=simple\n"
        f'Environment="PYTHONPATH={src_dir}"\n'
        f'ExecStart="{python_bin}" -m dx_ink.cli watch\n'
        "Restart=on-failure\n"
        "RestartSec=2\n"
        "UMask=0077\n\n"
        "[Install]\n"
        "WantedBy=graphical-session.target\n"
    )
    unit.write_text(content, encoding="utf-8")
    return unit


def _read_keybinding_list(gsettings: str) -> list[str]:
    res = subprocess.run(
        [gsettings, "get", MEDIA_KEYS_SCHEMA, "custom-keybindings"],
        capture_output=True,
        text=True,
        timeout=3,
        check=False,
    )
    raw = res.stdout.strip()
    if not raw or raw.startswith("@as"):
        return []
    try:
        parsed = ast.literal_eval(raw)
        return [str(x) for x in parsed] if isinstance(parsed, list) else []
    except (ValueError, SyntaxError):
        return []


def get_hotkey_status() -> dict:
    gsettings = shutil.which("gsettings")
    if not gsettings:
        return {"installed": False, "binding": "", "human_key": "", "command": str(toggle_script_path())}
    paths = _read_keybinding_list(gsettings)
    if KEYBINDING_PATH not in paths:
        return {"installed": False, "binding": "", "human_key": "", "command": str(toggle_script_path())}
    b = subprocess.run([gsettings, "get", KEYBINDING_SCHEMA, "binding"], capture_output=True, text=True, timeout=3, check=False).stdout.strip().strip("'")
    c = subprocess.run([gsettings, "get", KEYBINDING_SCHEMA, "command"], capture_output=True, text=True, timeout=3, check=False).stdout.strip().strip("'")
    return {"installed": bool(b), "binding": b, "human_key": _gnome_to_human_key(b), "command": c}


def register_gnome_hotkey(binding: str = DEFAULT_BINDING, command: str = "") -> dict:
    cmd = command or str(ensure_toggle_script())
    gsettings = shutil.which("gsettings")
    if not gsettings:
        sync_dx_key_registry(binding, cmd)
        return {"ok": False, "error": "gsettings not found", "binding": binding, "command": cmd}

    paths = _read_keybinding_list(gsettings)
    if KEYBINDING_PATH not in paths:
        paths.append(KEYBINDING_PATH)
    list_literal = "[" + ", ".join(f"'{p}'" for p in paths) + "]"
    try:
        subprocess.run([gsettings, "set", MEDIA_KEYS_SCHEMA, "custom-keybindings", list_literal], check=True, timeout=3)
        subprocess.run([gsettings, "set", KEYBINDING_SCHEMA, "name", "DX Ink ADHD Handwriting Pad"], check=True, timeout=3)
        subprocess.run([gsettings, "set", KEYBINDING_SCHEMA, "command", cmd], check=True, timeout=3)
        subprocess.run([gsettings, "set", KEYBINDING_SCHEMA, "binding", binding], check=True, timeout=3)
        sync_dx_key_registry(binding, cmd)
        return {"ok": True, "binding": binding, "human_key": _gnome_to_human_key(binding), "command": cmd}
    except (OSError, subprocess.SubprocessError) as exc:
        return {"ok": False, "error": str(exc), "binding": binding, "command": cmd}


def unregister_gnome_hotkey() -> dict:
    gsettings = shutil.which("gsettings")
    if gsettings:
        paths = [p for p in _read_keybinding_list(gsettings) if p != KEYBINDING_PATH]
        list_literal = "[" + ", ".join(f"'{p}'" for p in paths) + "]"
        try:
            subprocess.run([gsettings, "set", MEDIA_KEYS_SCHEMA, "custom-keybindings", list_literal], check=True, timeout=3)
        except (OSError, subprocess.SubprocessError):
            pass
    sync_dx_key_registry("", "", remove=True)
    return {"ok": True, "removed": True}
