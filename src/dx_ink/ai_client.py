"""Vision LLM client for DX Ink: parses messy handwriting, sketches, and stroke kinematics."""
from __future__ import annotations

import base64
from dataclasses import dataclass, field
import json
from pathlib import Path
import re
from typing import Any
import urllib.error
import urllib.parse
import urllib.request

from .config import load_config, resolve_api_key

SYSTEM_PROMPTS: dict[str, str] = {
    "direct": (
        "You are DX Ink, a seamless screen-native ADHD ink assistant. "
        "The user drew directly on top of their live screen (transparent overlay) with redline or ivory-gold haloed ink. "
        "Look closely at their handwritten strokes first:\n"
        "- If they circled, underlined, or drew an arrow pointing to specific on-screen text/code/formula/UI, "
        "interpret their intent directly against that marked on-screen region and give a crisp intuitive answer/action.\n"
        "- If they simply scribbled a freehand note, reminder, or random distracting thought anywhere over an unrelated background window, "
        "IGNORE the unrelated background app and transcribe/park ONLY their handwritten thought!\n"
        "Rules: NEVER lecture, NEVER write essays. Return STRICT JSON ONLY with keys:\n"
        '  "mood_state": "calm"|"spark"|"scattered"|"overwhelmed",\n'
        '  "transcript": concise summary of what they wrote or circled,\n'
        '  "one_tiny_step": ONE concrete 2-minute micro-step (or "" if pure lookup/note),\n'
        '  "parked_items": array of 1-4 objects {"kind": "todo"|"note"|"lookup", "text": "...", "answer": "..."}. '
        'For "lookup" (a circled question or distracting query), put a crisp 1-2 sentence intuitive answer in "answer",\n'
        '  "reply_one_liner": one ultra-crisp Chinese sentence (<42 chars) for a floating micro-toast.'
    ),
    "park": (
        "You are DX Ink, a calm, ultra-concise ADHD thought-parking companion. "
        "The user just scribbled raw handwriting or sketches on a drawing tablet to dump brain clutter "
        "WITHOUT leaving their main focus task. "
        "Rules: NEVER lecture, NEVER produce walls of text, NEVER overwhelm with big lists. "
        "Read the handwritten image (Chinese/English/mixed/diagrams) plus pen kinematics. "
        "Return STRICT JSON ONLY with keys:\n"
        '  "mood_state": one of "calm", "spark", "scattered", "overwhelmed",\n'
        '  "transcript": faithful concise transcription/summary of what was written or drawn,\n'
        '  "one_tiny_step": ONE concrete 2-minute micro-step (or empty string if pure note/question),\n'
        '  "parked_items": array of 1-4 objects {"kind": "todo"|"note"|"lookup", "text": "...", "answer": "..."}. '
        'If kind is "lookup" (a random distracting question the user scribbled), put a crisp 1-2 sentence answer in "answer" so they do not need to open a browser!,\n'
        '  "reply_one_liner": one warm, crisp Chinese sentence (<45 chars) reassuring the user everything is safely caught.'
    ),
    "start": (
        "You are DX Ink in 2-Minute Anti-Paralysis Mode for an ADHD user who is stuck starting a task. "
        "The user scribbled whatever is blocking them (even chaotic scribbles or 2 messy words). "
        "DO NOT give advice essays or multi-step plans. Shrink the barrier to something laughably tiny (takes <=2 minutes). "
        "Return STRICT JSON ONLY with keys:\n"
        '  "mood_state": one of "calm", "spark", "scattered", "overwhelmed",\n'
        '  "transcript": short summary of what is blocking them,\n'
        '  "one_tiny_step": ONE ridiculously concrete 2-minute physical starter action (e.g. "只打开 train.py 写下 3 行注释"),\n'
        '  "parked_items": array of optional secondary worries parked away (0-3 items),\n'
        '  "reply_one_liner": one grounded, non-preachy Chinese sentence (<40 chars).'
    ),
    "screen": (
        "You are DX Ink Screen Redline Explainer for an ADHD user. "
        "The image is a screenshot annotated with handwritten red/ink circles, arrows, or questions. "
        "Focus directly on the circled/marked region. Explain it cleanly without fluff. "
        "Return STRICT JSON ONLY with keys:\n"
        '  "mood_state": "spark",\n'
        '  "transcript": what the user circled/asked,\n'
        '  "one_tiny_step": immediate next action if applicable (else ""),\n'
        '  "parked_items": [{"kind": "lookup", "text": "marked question/region", "answer": "crisp 2-3 sentence explanation with clear intuition"}],\n'
        '  "reply_one_liner": ultra-crisp 1-sentence core takeaway in Chinese (<55 chars).'
    ),
}


@dataclass
class ParseResult:
    ok: bool
    mood_state: str = "calm"
    transcript: str = ""
    one_tiny_step: str = ""
    parked_items: list[dict[str, str]] = field(default_factory=list)
    reply_one_liner: str = ""
    model: str = ""
    error: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "mood_state": self.mood_state,
            "transcript": self.transcript,
            "one_tiny_step": self.one_tiny_step,
            "parked_items": self.parked_items,
            "reply_one_liner": self.reply_one_liner,
            "model": self.model,
            "error": self.error,
        }


def _is_loopback(url: str) -> bool:
    host = (urllib.parse.urlparse(url).hostname or "").lower()
    return host in ("127.0.0.1", "localhost", "::1")


def _build_opener(url: str) -> urllib.request.OpenerDirector:
    if _is_loopback(url):
        return urllib.request.build_opener(urllib.request.ProxyHandler({}))
    return urllib.request.build_opener()


def _extract_json_object(raw: str) -> dict[str, Any]:
    text = (raw or "").strip()
    if not text:
        return {}
    # Strip markdown code fences if present
    fenced = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, flags=re.S)
    if fenced:
        text = fenced.group(1).strip()
    try:
        parsed = json.loads(text)
        if isinstance(parsed, dict):
            return parsed
    except ValueError:
        pass
    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end > start:
        try:
            parsed = json.loads(text[start : end + 1])
            if isinstance(parsed, dict):
                return parsed
        except ValueError:
            pass
    return {"transcript": text[:240], "reply_one_liner": text[:60]}


def check_ai_health(cfg: dict[str, Any] | None = None) -> dict[str, Any]:
    cfg = cfg or load_config()
    base = str(cfg.get("ai_base_url", "http://127.0.0.1:8317/v1")).rstrip("/")
    model = str(cfg.get("ai_model", "gpt-6-sol"))
    key = resolve_api_key(cfg)
    url = f"{base}/models"
    headers = {"Accept": "application/json"}
    if key:
        headers["Authorization"] = f"Bearer {key}"
    req = urllib.request.Request(url, headers=headers)
    try:
        with _build_opener(url).open(req, timeout=3) as resp:
            body = json.loads(resp.read().decode("utf-8", errors="replace"))
            models = [m.get("id", "") for m in (body.get("data") or []) if isinstance(m, dict)]
            return {
                "ok": True,
                "base_url": base,
                "model": model,
                "key_present": bool(key),
                "model_available": (model in models) if models else True,
                "models_count": len(models),
            }
    except Exception as exc:
        return {
            "ok": False,
            "base_url": base,
            "model": model,
            "key_present": bool(key),
            "error": str(exc),
        }


def parse_ink_image(
    image_path: str | Path,
    *,
    mode: str = "park",
    kinematics_summary: str = "",
    workspace_name: str = "",
    cfg: dict[str, Any] | None = None,
) -> ParseResult:
    """Send a rendered handwriting/sketch PNG to the local Vision LLM and return structured ADHD output."""
    cfg = cfg or load_config()
    if not cfg.get("ai_enabled", True):
        return ParseResult(
            ok=False,
            reply_one_liner="已本地保存笔迹（AI 解析已关闭）",
            error="ai_disabled",
        )

    img_file = Path(image_path)
    if not img_file.is_file():
        return ParseResult(ok=False, reply_one_liner="未找到画布图片", error="image_not_found")

    base = str(cfg.get("ai_base_url", "http://127.0.0.1:8317/v1")).rstrip("/")
    model = str(cfg.get("ai_model", "gpt-6-sol"))
    timeout_s = float(cfg.get("ai_timeout_s", 30))
    key = resolve_api_key(cfg)

    b64 = base64.b64encode(img_file.read_bytes()).decode("ascii")
    sys_prompt = SYSTEM_PROMPTS.get(mode, SYSTEM_PROMPTS["park"])
    user_meta = f"Mode: {mode}."
    if workspace_name:
        user_meta += f" Active workspace: {workspace_name}."
    if kinematics_summary:
        user_meta += f" Pen kinematics: {kinematics_summary}."
    user_meta += " Parse this handwriting/sketch and respond in strict JSON."

    payload = json.dumps(
        {
            "model": model,
            "temperature": 0.2,
            "messages": [
                {"role": "system", "content": sys_prompt},
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": user_meta},
                        {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{b64}"}},
                    ],
                },
            ],
        },
        ensure_ascii=False,
    ).encode("utf-8")

    url = f"{base}/chat/completions"
    headers = {"Content-Type": "application/json"}
    if key:
        headers["Authorization"] = f"Bearer {key}"

    req = urllib.request.Request(url, data=payload, headers=headers, method="POST")
    try:
        with _build_opener(url).open(req, timeout=timeout_s) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
        content = ""
        choices = data.get("choices") or []
        if choices and isinstance(choices[0], dict):
            msg = choices[0].get("message") or {}
            content = str(msg.get("content") or "")
        parsed = _extract_json_object(content)
        raw_items = parsed.get("parked_items")
        items: list[dict[str, str]] = []
        if isinstance(raw_items, list):
            for it in raw_items[:6]:
                if isinstance(it, dict) and str(it.get("text", "")).strip():
                    items.append(
                        {
                            "kind": str(it.get("kind", "note")).strip().lower(),
                            "text": str(it.get("text", "")).strip(),
                            "answer": str(it.get("answer", "")).strip(),
                        }
                    )
        transcript = str(parsed.get("transcript", "")).strip()
        one_step = str(parsed.get("one_tiny_step", "")).strip()
        mood = str(parsed.get("mood_state", "calm")).strip().lower()
        if mood not in ("calm", "spark", "scattered", "overwhelmed"):
            mood = "calm"
        reply = str(parsed.get("reply_one_liner", "")).strip()
        if not reply:
            reply = f"已接住！先做：{one_step[:28]}" if one_step else "已安全停泊进盲盒，安心回到主线。"
        return ParseResult(
            ok=True,
            mood_state=mood,
            transcript=transcript,
            one_tiny_step=one_step,
            parked_items=items,
            reply_one_liner=reply,
            model=model,
        )
    except urllib.error.HTTPError as exc:
        err_body = exc.read().decode("utf-8", errors="replace")[:200]
        return ParseResult(
            ok=False,
            reply_one_liner="笔迹已存盘，AI 暂时离线（可稍后重试）",
            model=model,
            error=f"HTTP {exc.code}: {err_body}",
        )
    except Exception as exc:
        return ParseResult(
            ok=False,
            reply_one_liner="笔迹已存盘，AI 暂时离线（可稍后重试）",
            model=model,
            error=str(exc),
        )
