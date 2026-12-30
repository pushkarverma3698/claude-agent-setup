"""Claude Code CLI adapter (passes brief on stdin, cleans env, isolates pgrp)."""
import os
from pathlib import Path

from adapters import (
    classify_error,
    clean_env,
    extract_reset_at,
    is_denied_text,
    make_result,
    parse_json_output,
    resolve_binary,
    run_in_pgrp,
)


# What each role gets instead of the full session start: 30k tokens became 11k (reviewer) and 14k (builder) on 2026-12-28.
# --tools alone is worse (82k): it switches tool search off, so every MCP schema loads. Always pair it with --strict-mcp-config.
TOOLS = {"reviewer": "Bash,Read", "builder": "Bash,Read,Edit,Write,Monitor,TaskStop"}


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
    profile_env=None,
) -> dict:
    """Run claude -p with the brief on stdin and return canonical result dict. With `account`, sign in as that account
    the way every routine does: claude-profile-env picks its config dir and token."""
    exe = resolve_binary("claude", env)
    conf_bin = (os.environ if env is None else env).get("CLAUDE_BIN") or ""
    config_err = "claude binary not found (PATH, CLAUDE_BIN, ~/.local/bin, /usr/local/bin)"
    if not exe and not account:   # T-271: a missing runner is a config block, not a failed build round
        return make_result("config", session_id=resume, model=model, error=config_err)
    cmd = [exe, "-p", "--model", model]
    if account:
        # the profile file hardcodes $claude; an explicit CLAUDE_BIN wins over it. Neither runnable: exit 78 = config.
        login = ('f=$1 a=$2 x=$3; shift 3; source "$f" "$a" || exit 64; [ -n "$x" ] && [ -x "$x" ] && claude=$x; '
                 '[ -x "$claude" ] || exit 78; exec "$claude" "$@"')
        cmd = ["bash", "-c", login, "claude-login", str(profile_env), account, conf_bin, *cmd[1:]]
    if effort:
        cmd += ["--effort", effort]
    cmd += ["--output-format", "json"]
    if role in TOOLS:
        cmd += ["--tools", TOOLS[role], "--strict-mcp-config"]
    if resume:
        cmd += ["--resume", resume]

    child_env = clean_env("claude", env)
    if role == "reviewer":  # minutes long, few pauses: a 5-minute cache write costs 1.25x input, the 1-hour default 2x. Builders wait on tests: 1 hour is cheaper there.
        child_env["CLAUDE_CODE_PROMPT_CACHE_TTL"] = "5m"
        child_env["AGENT_ROLE"] = "reviewer"   # verdict-stop.py leaves it alone: its extra turn replaced the JSON answer
    rc, stdout, stderr, timed_out, elapsed = run_in_pgrp(
        cmd, cwd=work_dir, env=child_env, timeout=timeout, stdin_text=brief_text, on_pgid=on_pgid
    )
    if account and rc == 78:
        return make_result("config", session_id=resume, model=model, seconds=elapsed, error=config_err)
    if rc is None:
        return make_result("error", session_id=resume, model=model, seconds=elapsed, error=stderr)
    if timed_out:
        return make_result(
            "timeout",
            session_id=resume,
            model=model,
            seconds=elapsed,
            error=f"timed out after {timeout}s",
        )

    parsed = parse_json_output(stdout)
    if parsed is None:
        combined = f"{stderr}\n{stdout}".strip()
        kind = classify_error(combined) or "error"
        return make_result(
            kind,
            session_id=resume,
            model=model,
            seconds=elapsed,
            reset_at=extract_reset_at(combined),
            error=combined[:300] or f"invalid JSON from claude (exit {rc})",
        )

    session_id = parsed.get("session_id") or resume
    usage = parsed.get("usage") if isinstance(parsed.get("usage"), dict) else {}
    cached = usage.get("cache_read_input_tokens")
    if cached is None:
        cached = usage.get("cache_read_tokens")
    write = int(usage.get("cache_creation_input_tokens") or 0)
    split = usage.get("cache_creation") if isinstance(usage.get("cache_creation"), dict) else {}
    tokens = {  # `in` is all input, cache reads and writes included, as in the run ledger
        "in": int(usage.get("input_tokens") or 0) + write + int(cached or 0),
        "out": int(usage.get("output_tokens") or 0),
        "cached": int(cached or 0),
        "cache_write": write,
        "cache_write_5m": int(split.get("ephemeral_5m_input_tokens") or 0),
    }
    text = parsed.get("result") if isinstance(parsed.get("result"), str) else ""
    is_error = bool(parsed.get("is_error"))
    raw_err = parsed.get("error")
    err_field = raw_err if isinstance(raw_err, str) else ""

    if rc != 0 or is_error:
        diag = "\n".join(x for x in (err_field, text, stderr) if x).strip()
        kind = classify_error(diag) or "error"
        return make_result(
            kind,
            session_id=session_id,
            model=model,
            tokens=tokens,
            seconds=elapsed,
            text=text,
            reset_at=extract_reset_at(diag),
            error=err_field or text.strip() or stderr.strip() or f"claude exited {rc}",
        )

    if is_denied_text(stderr):
        return make_result(
            "denied",
            session_id=session_id,
            model=model,
            tokens=tokens,
            seconds=elapsed,
            text=text,
            reset_at=extract_reset_at(stderr),
            error=stderr.strip() or "permission denied",
        )

    if not text.strip():
        kind = classify_error(stderr) or "empty"
        return make_result(
            kind,
            session_id=session_id,
            model=model,
            tokens=tokens,
            seconds=elapsed,
            text=text,
            reset_at=extract_reset_at(stderr),
            error=stderr.strip() or "empty response",
        )

    return make_result(
        "ok",
        session_id=session_id,
        model=model,
        tokens=tokens,
        seconds=elapsed,
        text=text,
        reset_at=None,
        error=None,
    )
