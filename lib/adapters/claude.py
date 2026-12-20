"""Claude Code CLI adapter (passes brief on stdin, cleans env, isolates pgrp)."""
from pathlib import Path

from adapters import (
    classify_error,
    clean_env,
    extract_reset_at,
    is_denied_text,
    make_result,
    parse_json_output,
    run_in_pgrp,
)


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
    del role
    cmd = ["claude", "-p", "--model", model]
    if account:
        login = 'f=$1 a=$2; shift 2; source "$f" "$a" || exit 64; exec "$claude" "$@"'
        cmd = ["bash", "-c", login, "claude-login", str(profile_env), account, *cmd[1:]]
    if effort:
        cmd += ["--effort", effort]
    cmd += ["--output-format", "json"]
    if resume:
        cmd += ["--resume", resume]

    child_env = clean_env("claude", env)
    rc, stdout, stderr, timed_out, elapsed = run_in_pgrp(
        cmd, cwd=work_dir, env=child_env, timeout=timeout, stdin_text=brief_text, on_pgid=on_pgid
    )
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
    tokens = {
        "in": int(usage.get("input_tokens") or 0),
        "out": int(usage.get("output_tokens") or 0),
        "cached": int(cached or 0),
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
