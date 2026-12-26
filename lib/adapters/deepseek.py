"""DeepSeek OpenAI-compatible API adapter (standard library only, never logs keys)."""
import json
import os
import time
import urllib.error
import urllib.request
from pathlib import Path

from adapters import classify_error, extract_reset_at, make_result

DEFAULT_API_BASE = "https://api.deepseek.com/v1"


def default_key_dir() -> Path:
    env_dir = os.environ.get("CLAUDE_LOGIN_KEYDIR")
    if env_dir:
        return Path(env_dir)
    home = os.environ.get("HOME", "/home/claude-agent")
    return Path(home) / ".config" / "agent-keys"


def load_api_key(account: str, key_dir=None):
    base = Path(key_dir) if key_dir else default_key_dir()
    p = base / account
    try:
        key = p.read_text(encoding="utf-8").strip()
        return key if key else None
    except OSError:
        return None


def _scrub(text: str, key: str) -> str:
    if not text or not key:
        return text or ""
    return text.replace(key, "[REDACTED]")


def run(
    role: str,
    model: str,
    effort,
    work_dir: Path,
    brief_text: str,
    resume=None,
    timeout=None,
    *,
    env=None,
    on_pgid=None,
    account=None,
    key_dir=None,
) -> dict:
    """Run one prompt against DeepSeek's chat completions API and return the canonical result dict."""
    del role, effort, work_dir, on_pgid
    t0 = time.monotonic()
    src_env = os.environ if env is None else env
    api_base = (src_env.get("DEEPSEEK_API_BASE") or DEFAULT_API_BASE).rstrip("/")
    api_key = load_api_key(account, key_dir) if account else (src_env.get("DEEPSEEK_API_KEY") or "").strip() or None
    if not api_key:
        return make_result(
            "auth",
            session_id=resume,
            model=model,
            seconds=round(time.monotonic() - t0, 3),
            error="missing DeepSeek API key",
        )

    payload = json.dumps(
        {
            "model": model,
            "messages": [{"role": "user", "content": brief_text}],
        }
    ).encode("utf-8")
    req = urllib.request.Request(
        f"{api_base}/chat/completions",
        data=payload,
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        },
        method="POST",
    )
    req_timeout = float(timeout) if timeout is not None else 180.0
    try:
        with urllib.request.urlopen(req, timeout=req_timeout) as resp:
            raw = resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        elapsed = round(time.monotonic() - t0, 3)
        try:
            body = _scrub(e.read().decode("utf-8", "replace"), api_key)
        except OSError:
            body = ""
        if e.code in (401, 403):
            kind = "auth"
        elif e.code == 429:
            kind = "limit"
        else:
            kind = classify_error(body) or "error"
        return make_result(
            kind,
            session_id=resume,
            model=model,
            seconds=elapsed,
            reset_at=extract_reset_at(body),
            error=body[:300] or f"HTTP {e.code}",
        )
    except (TimeoutError, urllib.error.URLError) as e:
        elapsed = round(time.monotonic() - t0, 3)
        reason = _scrub(str(e), api_key)
        is_timeout = isinstance(e, TimeoutError) or "timed out" in reason.lower()
        return make_result(
            "timeout" if is_timeout else (classify_error(reason) or "error"),
            session_id=resume,
            model=model,
            seconds=elapsed,
            error=reason[:300] or "request failed",
        )

    elapsed = round(time.monotonic() - t0, 3)
    try:
        parsed = json.loads(raw)
    except ValueError:
        return make_result("error", session_id=resume, model=model, seconds=elapsed, error="invalid JSON from deepseek")

    choices = parsed.get("choices") if isinstance(parsed, dict) else None
    text = ""
    if isinstance(choices, list) and choices:
        msg = choices[0].get("message") if isinstance(choices[0], dict) else None
        if isinstance(msg, dict) and isinstance(msg.get("content"), str):
            text = msg["content"]

    usage = parsed.get("usage") if isinstance(parsed, dict) and isinstance(parsed.get("usage"), dict) else {}
    tokens = {
        "in": int(usage.get("prompt_tokens") or 0),
        "out": int(usage.get("completion_tokens") or 0),
        "cached": int(usage.get("prompt_cache_hit_tokens") or 0),
    }
    session_id = parsed.get("id") if isinstance(parsed, dict) and isinstance(parsed.get("id"), str) else resume
    if not text.strip():
        return make_result("empty", session_id=session_id, model=model, tokens=tokens, seconds=elapsed, error="empty response")
    return make_result("ok", session_id=session_id, model=model, tokens=tokens, seconds=elapsed, text=text)
