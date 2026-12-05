"""CLI entrypoint for DX Ink (`dx i`, `dx ink`, `dx pad`, `dx-ink`)."""
from __future__ import annotations

import argparse
from datetime import datetime
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time

from . import __version__
from .ai_client import check_ai_health, parse_ink_image
from .config import config_path, get_config_dir, get_state_dir, load_config, save_config, write_private_file
from .context_bridge import ContextBridge
from .daemon import InkDaemon, is_daemon_running, send_command
from .hotkey import (
    DEFAULT_BINDING,
    ensure_systemd_service,
    ensure_toggle_script,
    get_hotkey_status,
    register_gnome_hotkey,
    unregister_gnome_hotkey,
)
from .sound import play_sfx
from .store import InkStore


def _open_store() -> InkStore:
    return InkStore(get_state_dir() / "ink.db")


def _detect_tablet_devices() -> list[str]:
    xinput = shutil.which("xinput")
    if not xinput or not os.environ.get("DISPLAY"):
        return []
    try:
        res = subprocess.run([xinput, "list", "--name-only"], capture_output=True, text=True, timeout=2, check=False)
        hits = []
        for line in res.stdout.splitlines():
            low = line.lower()
            if any(k in low for k in ("wacom", "stylus", "pen", "tablet", "huion", "xp-pen", "ugtablet", "gaomon", "veikk", "eraser")):
                hits.append(line.strip())
        return hits
    except (OSError, subprocess.SubprocessError):
        return []


def build_status() -> dict:
    cfg = load_config()
    store = _open_store()
    drifted_now = store.drift_old_items(float(cfg.get("drift_hours", 48)))
    bridge = ContextBridge()
    focus = bridge.pick_single_task()
    ai = check_ai_health(cfg)
    return {
        "ok": True,
        "version": __version__,
        "daemon_running": is_daemon_running(),
        "theme": cfg.get("theme"),
        "grid": cfg.get("grid"),
        "config_file": str(config_path()),
        "db_file": str(get_state_dir() / "ink.db"),
        "stats": store.stats(),
        "drifted_now": drifted_now,
        "focus": {
            "workspace": focus.workspace_name,
            "branch": focus.git_branch,
            "todo_id": focus.todo_id,
            "todo_title": focus.todo_title,
        },
        "ai": ai,
        "hotkey": get_hotkey_status(),
        "tablets": _detect_tablet_devices(),
    }


def setup_runtime() -> dict:
    rt = get_config_dir() / "runtime.json"
    write_private_file(rt, json.dumps({"python": sys.executable}, indent=2) + "\n")
    return {"ok": True, "runtime_file": str(rt), "python": sys.executable}


def start_daemon() -> dict:
    if is_daemon_running():
        return {"ok": True, "already_running": True}
    src = Path(__file__).resolve().parents[1]
    systemctl = shutil.which("systemctl")
    if systemctl and os.environ.get("DISPLAY"):
        ensure_systemd_service(sys.executable, src)
        subprocess.run([systemctl, "--user", "daemon-reload"], capture_output=True, timeout=5, check=False)
        subprocess.run([systemctl, "--user", "enable", "--now", "dx-ink.service"], capture_output=True, timeout=5, check=False)
        for _ in range(30):
            if is_daemon_running():
                return {"ok": True, "started": True, "systemd": True}
            time.sleep(0.1)
    env = dict(os.environ)
    env["PYTHONPATH"] = str(src) + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    subprocess.Popen(
        [sys.executable, "-m", "dx_ink.cli", "watch"],
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    for _ in range(30):
        if is_daemon_running():
            return {"ok": True, "started": True, "systemd": False}
        time.sleep(0.1)
    return {"ok": False, "started": False}


def stop_daemon() -> dict:
    if is_daemon_running():
        send_command("quit", timeout=1.0)
    systemctl = shutil.which("systemctl")
    if systemctl:
        subprocess.run([systemctl, "--user", "stop", "dx-ink.service"], capture_output=True, timeout=4, check=False)
    return {"ok": True, "stopped": not is_daemon_running()}


def _launch_overlay(mode: str = "direct", *, render_preview: str = "", demo: bool = False) -> int:
    if not render_preview and is_daemon_running():
        cmd = "toggle" if mode == "toggle" else mode
        resp = send_command(cmd)
        if resp and resp.get("ok"):
            return 0

    if render_preview and not os.environ.get("QT_QPA_PLATFORM") and not os.environ.get("DISPLAY"):
        os.environ["QT_QPA_PLATFORM"] = "offscreen"

    from PyQt5 import QtWidgets
    from .overlay import ScreenInkOverlay

    cfg = load_config()
    store = _open_store()
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(["dx-ink"])
    init_mode = "direct" if mode in ("toggle", "park", "screen", "overlay") else mode
    ov = ScreenInkOverlay(store, bridge=ContextBridge(), cfg=cfg, standalone=True, initial_mode=init_mode)

    if render_preview:
        out = ov.render_overlay_preview(render_preview, demo=demo)
        print(json.dumps({"ok": True, "rendered": str(out), "surface": "overlay"}, ensure_ascii=False))
        return 0

    ov.activate_on_active_monitor(init_mode)
    return int(app.exec_())


def _launch_board(mode: str = "park", *, render_preview: str = "", theme_override: str = "", demo: bool = False) -> int:
    if not render_preview and is_daemon_running():
        resp = send_command("board")
        if resp and resp.get("ok"):
            return 0

    if render_preview and not os.environ.get("QT_QPA_PLATFORM") and not os.environ.get("DISPLAY"):
        os.environ["QT_QPA_PLATFORM"] = "offscreen"

    from PyQt5 import QtWidgets
    from .pad_window import InkPadWindow

    cfg = load_config()
    if theme_override in ("paper", "obsidian"):
        cfg["theme"] = theme_override
    store = _open_store()
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(["dx-ink"])
    init_mode = "park" if mode in ("toggle", "board") else mode
    win = InkPadWindow(store, bridge=ContextBridge(), cfg=cfg, standalone=True, initial_mode=init_mode)

    if render_preview:
        out = win.render_preview(render_preview, sample_ink=True, demo=demo)
        print(json.dumps({"ok": True, "rendered": str(out), "theme": win.theme.name}, ensure_ascii=False))
        return 0

    win.show_and_focus(mode=init_mode)
    return int(app.exec_())


def build_doctor() -> dict:
    st = build_status()
    modules = {
        name: importlib.util.find_spec(name) is not None
        for name in ("PyQt5", "PIL", "textual", "yaml", "sqlite3")
    }
    tools = {
        name: bool(shutil.which(name))
        for name in ("dx", "socat", "gsettings", "xinput", "pw-play", "paplay", "aplay", "systemctl")
    }
    st["python"] = sys.executable
    st["session"] = os.environ.get("XDG_SESSION_TYPE", "unknown")
    st["display_present"] = bool(os.environ.get("DISPLAY"))
    st["modules"] = modules
    st["tools"] = tools
    st["ok"] = bool(modules["PyQt5"] and modules["sqlite3"])
    return st


def _print_help() -> None:
    print(
        "DX Ink (dx i / dx ink / dx pad) — 零窗口全屏透明 ADHD 屏幕直写墨水层\n\n"
        "常用命令:\n"
        "  dx i                           在当前屏幕上激活/收起全屏透明墨水层 (Super+Shift+I)\n"
        "  dx i direct|start|fidget       直达透明直写 / 2分钟破冰 / 透明解压光轨\n"
        "  dx i board                     打开独立 Paper/Obsidian 经典手写白板（可选）\n"
        "  dx i inbox [--all] [--json]    查看停泊盲盒与 AI 预答\n"
        "  dx i done <id>                 完成一条盲盒条目并记微胜利\n"
        "  dx i win [--add '...']         查看今日微胜利正向战报\n"
        "  dx i search <kw> [--json]      FTS5 搜索历史手写页\n"
        "  dx i parse <png> [--mode ...]  命令行调用本地视觉 AI 解析手写/圈屏图\n"
        "  dx i wait -- <cmd...>          跑长命令期间在透明桌面划光轨解压，完成自动响铃\n"
        "  dx i tui                       打开终端盲盒与手写档案面板\n"
        "  dx i status / doctor [--json]  查看状态与硬件/AI自检\n"
        "  dx i setup / hotkey install    初始化运行时、热键与常驻守护进程"
    )


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if not args or args[0] in ("-h", "--help", "help"):
        _print_help()
        return 0

    cmd, rest = args[0], args[1:]

    if cmd in ("toggle", "overlay", "direct", "park", "start", "fidget", "screen"):
        p = argparse.ArgumentParser(prog=f"dx i {cmd}")
        p.add_argument("--render-preview", default="", help="Render transparent overlay preview PNG and exit")
        p.add_argument("--demo", action="store_true", help="Populate sanitized demo strokes & IDE backdrop for preview")
        ns = p.parse_args(rest)
        return _launch_overlay(cmd, render_preview=ns.render_preview, demo=ns.demo)

    if cmd in ("board", "popup"):
        p = argparse.ArgumentParser(prog=f"dx i {cmd}")
        p.add_argument("--render-preview", default="", help="Render classic pad UI to PNG and exit")
        p.add_argument("--theme", default="", choices=("", "paper", "obsidian"))
        p.add_argument("--demo", action="store_true", help="Populate sanitized demo focus & metrics for preview")
        ns = p.parse_args(rest)
        return _launch_board("park", render_preview=ns.render_preview, theme_override=ns.theme, demo=ns.demo)

    if cmd == "toast":
        msg = " ".join(rest).strip()
        if msg and is_daemon_running():
            send_command(f"toast:{msg}")
        return 0

    if cmd == "status":
        p = argparse.ArgumentParser(prog="dx ink status")
        p.add_argument("--json", action="store_true")
        ns = p.parse_args(rest)
        st = build_status()
        if ns.json:
            print(json.dumps(st, ensure_ascii=False, indent=2))
        else:
            s = st["stats"]
            ai_tag = f"AI ok ({st['ai'].get('model')})" if st["ai"].get("ok") else "AI offline"
            hk = st["hotkey"].get("human_key") or "未绑定"
            tabs = f" · 数位板 {len(st['tablets'])}" if st["tablets"] else ""
            print(
                f"DX Ink v{st['version']} · 主题 {st['theme']} · 盲盒 {s['inbox_count']} · "
                f"今日胜利 ★{s['wins_today']} · 手写页 {s['pages_total']} · "
                f"守护 {'on' if st['daemon_running'] else 'off'} · 热键 {hk} · {ai_tag}{tabs}"
            )
            if st["focus"]["todo_title"]:
                print(f"  🎯 当前唯一焦点 [{st['focus']['workspace']}]: {st['focus']['todo_title']}")
        return 0

    if cmd == "doctor":
        p = argparse.ArgumentParser(prog="dx ink doctor")
        p.add_argument("--json", action="store_true")
        ns = p.parse_args(rest)
        doc = build_doctor()
        if ns.json:
            print(json.dumps(doc, ensure_ascii=False, indent=2))
        else:
            print(f"DX Ink Doctor · ok={doc['ok']} · python={doc['python']}")
            print(f"  modules : {doc['modules']}")
            print(f"  ai      : {doc['ai']}")
            print(f"  hotkey  : {doc['hotkey']}")
            print(f"  tablets : {doc['tablets'] or '未检测到外接数位板（鼠标/触控板压感模拟可用）'}")
        return 0 if doc["ok"] else 1

    if cmd == "inbox":
        p = argparse.ArgumentParser(prog="dx i inbox")
        p.add_argument("--all", action="store_true", help="Include done & 48h drifted items")
        p.add_argument("--limit", type=int, default=30)
        p.add_argument("--json", action="store_true")
        ns = p.parse_args(rest)
        store = _open_store()
        store.drift_old_items(float(load_config().get("drift_hours", 48)))
        items = store.list_parked(include_all=ns.all, limit=ns.limit)
        if ns.json:
            print(json.dumps({"ok": True, "count": len(items), "items": items}, ensure_ascii=False, indent=2))
        else:
            if not items:
                print("📦 停机坪盲盒为空。")
                return 0
            for it in items:
                tag = {"todo": "📌", "note": "📝", "lookup": "🔎"}.get(it["kind"], "•")
                state_badge = "" if it["state"] == "inbox" else f" [{it['state']}]"
                print(f"  {it['id']} {tag}{state_badge} {it['text']}")
                if it.get("answer"):
                    print(f"       ↳ {it['answer']}")
        return 0

    if cmd == "done":
        p = argparse.ArgumentParser(prog="dx i done")
        p.add_argument("item_id")
        p.add_argument("--json", action="store_true")
        ns = p.parse_args(rest)
        store = _open_store()
        updated = store.set_parked_state(ns.item_id, "done")
        win = None
        if updated:
            win = store.record_win(updated["text"], source="cli", workspace_name=updated.get("workspace_name", ""))
            play_sfx("slash", enabled=bool(load_config().get("sound_enabled", True)))
        out = {"ok": bool(updated), "item": updated, "win": win}
        if ns.json:
            print(json.dumps(out, ensure_ascii=False, indent=2))
        elif updated:
            print(f"✓ 达成微胜利：{updated['id']} · {updated['text']}")
        else:
            print(f"未找到盲盒条目：{ns.item_id}", file=sys.stderr)
        return 0 if updated else 1

    if cmd == "win":
        p = argparse.ArgumentParser(prog="dx i win")
        p.add_argument("--all", action="store_true")
        p.add_argument("--add", default="", help="Manually log a quick dopamine win")
        p.add_argument("--json", action="store_true")
        ns = p.parse_args(rest)
        store = _open_store()
        if ns.add.strip():
            _, ws_name, _ = ContextBridge().latest_workspace()
            row = store.record_win(ns.add.strip(), source="manual", workspace_name=ws_name)
            play_sfx("slash", enabled=bool(load_config().get("sound_enabled", True)))
            if ns.json:
                print(json.dumps({"ok": True, "win": row}, ensure_ascii=False, indent=2))
            else:
                print(f"★ 已记入今日微胜利：{row['title']}")
            return 0
        wins = store.list_wins(today_only=not ns.all)
        if ns.json:
            print(json.dumps({"ok": True, "count": len(wins), "wins": wins}, ensure_ascii=False, indent=2))
        else:
            if not wins:
                print("今天还没有记录微胜利——在手写板顶部横划完成一件 2 分钟小事吧。")
                return 0
            print(f"★ 今日微胜利战报（共 {len(wins)} 件）：")
            for w in wins:
                t_str = datetime.fromtimestamp(w["created_at"]).strftime("%H:%M")
                print(f"  {t_str}  ✓ {w['title']}  [{w['source']}]")
        return 0

    if cmd in ("search", "pages"):
        p = argparse.ArgumentParser(prog=f"dx i {cmd}")
        p.add_argument("query", nargs="*")
        p.add_argument("--limit", type=int, default=20)
        p.add_argument("--json", action="store_true")
        ns = p.parse_args(rest)
        store = _open_store()
        q = " ".join(ns.query).strip()
        rows = store.search_pages(q, limit=ns.limit) if q else store.list_pages(limit=ns.limit)
        if ns.json:
            print(json.dumps({"ok": True, "count": len(rows), "pages": rows}, ensure_ascii=False, indent=2))
        else:
            if not rows:
                print("没有匹配的手写页。")
                return 0
            for r in rows:
                t_str = datetime.fromtimestamp(r["created_at"]).strftime("%m-%d %H:%M")
                txt = r.get("transcript") or r.get("ai_reply") or "(无转写)"
                print(f"  {r['id']}  {t_str} [{r['mode']}] {txt[:72]}")
        return 0

    if cmd == "parse":
        p = argparse.ArgumentParser(prog="dx i parse")
        p.add_argument("image", help="Path to handwriting/sketch PNG")
        p.add_argument("--mode", default="direct", choices=("direct", "park", "start", "screen"))
        p.add_argument("--json", action="store_true")
        ns = p.parse_args(rest)
        _, ws_name, _ = ContextBridge().latest_workspace()
        res = parse_ink_image(ns.image, mode=ns.mode, workspace_name=ws_name)
        if ns.json:
            print(json.dumps(res.to_dict(), ensure_ascii=False, indent=2))
        else:
            print(f"✦ {res.reply_one_liner}")
            if res.transcript:
                print(f"  转写: {res.transcript}")
            if res.one_tiny_step:
                print(f"  🎯 2分钟第一步: {res.one_tiny_step}")
            for it in res.parked_items:
                print(f"  [{it['kind']}] {it['text']}" + (f" -> {it['answer']}" if it.get("answer") else ""))
        return 0 if res.ok else 1

    if cmd == "wait":
        cmd_parts = rest[1:] if rest and rest[0] == "--" else rest
        if not cmd_parts:
            print("用法: dx i wait -- <需要等待的耗时命令>", file=sys.stderr)
            return 2
        if is_daemon_running():
            send_command("fidget")
        t0 = time.monotonic()
        proc = subprocess.run(cmd_parts)
        elapsed = time.monotonic() - t0
        label = " ".join(cmd_parts)[:42]
        msg = f"完成 ({elapsed:.1f}s, exit={proc.returncode}): {label}"
        if is_daemon_running():
            send_command(f"notify_done:{msg}")
        else:
            play_sfx("ready", enabled=bool(load_config().get("sound_enabled", True)))
        return proc.returncode

    if cmd == "watch":
        return InkDaemon().run()

    if cmd in ("serve", "daemon-start"):
        print(json.dumps(start_daemon(), ensure_ascii=False, indent=2))
        return 0

    if cmd == "stop":
        print(json.dumps(stop_daemon(), ensure_ascii=False, indent=2))
        return 0

    if cmd == "hotkey":
        p = argparse.ArgumentParser(prog="dx i hotkey")
        p.add_argument("sub", nargs="?", default="status", choices=("status", "install", "set", "remove", "off"))
        p.add_argument("binding", nargs="?", default=DEFAULT_BINDING)
        ns = p.parse_args(rest)
        if ns.sub == "status":
            out = get_hotkey_status()
        elif ns.sub in ("remove", "off"):
            out = unregister_gnome_hotkey()
        else:
            ensure_toggle_script()
            hk = register_gnome_hotkey(ns.binding)
            dm = start_daemon() if os.environ.get("DISPLAY") else {"ok": False, "skipped": "no_display"}
            out = {"ok": bool(hk.get("ok")), "hotkey": hk, "daemon": dm}
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 0 if out.get("ok", True) else 1

    if cmd == "config":
        cfg = load_config()
        if not rest or rest[0] == "show":
            print(json.dumps(cfg, ensure_ascii=False, indent=2))
            return 0
        if rest[0] == "set" and len(rest) >= 3:
            k, raw_v = rest[1], rest[2]
            val: object = raw_v
            if raw_v.lower() in ("true", "false"):
                val = raw_v.lower() == "true"
            else:
                try:
                    val = int(raw_v)
                except ValueError:
                    try:
                        val = float(raw_v)
                    except ValueError:
                        val = raw_v
            cfg[k] = val
            save_config(cfg)
            print(json.dumps({"ok": True, "key": k, "value": val}, ensure_ascii=False))
            return 0
        print("用法: dx i config show | dx i config set <key> <value>", file=sys.stderr)
        return 2

    if cmd == "setup":
        p = argparse.ArgumentParser(prog="dx i setup")
        p.add_argument("--no-daemon", action="store_true")
        p.add_argument("--binding", default=DEFAULT_BINDING)
        ns = p.parse_args(rest)
        rt = setup_runtime()
        script = ensure_toggle_script()
        hk = register_gnome_hotkey(ns.binding, command=str(script))
        dm = {"skipped": True} if ns.no_daemon else start_daemon()
        out = {"ok": True, "runtime": rt, "toggle_script": str(script), "hotkey": hk, "daemon": dm}
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 0

    if cmd == "tui":
        from .tui import InkTUI
        InkTUI().run()
        return 0

    print(f"Unknown dx ink subcommand: {cmd}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
