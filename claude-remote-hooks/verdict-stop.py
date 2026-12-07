#!/usr/bin/env python3
"""Stop hook, two checks on the closing message: work must carry a verdict, and a question to the founder must be his.

2026-11-04 audit of phone and Mac sessions: turns ended on a summary or an offer, and the founder had to ask what state
the work was in. The closing message of such a turn carries one line:
  Verdict: YES
  Verdict: NO: <blocker>, checked with <command>

2026-12-07 (T-85): sessions ended on "want me to...?" and option menus over reversible choices. A turn that closes on a
question (in the message, or in the desktop app's wrap_up `ask`) must start a line with one of the 5 ask classes:
  money:  send:  irreversible:  access:  personal fact:

Exit 2 sends the reason back to Claude. Only once per stop (stop_hook_active), so this can never loop. Read-only turns
need no verdict. Subagents fire SubagentStop, so they are not touched.
Installed to /opt/agent-rules/hooks on the VPS and ~/.claude/hooks on the laptop. Test: test-verdict-stop.sh.
"""
import json, os, re, sys

EDIT_TOOLS = {"Edit", "Write", "MultiEdit", "NotebookEdit"}
SHIP = re.compile(r"\bgit\s+(?:-C\s+\S+\s+)?(?:commit|push|merge)\b|\bgh\s+pr\s+(?:create|merge|ready)\b")
VERDICT = re.compile(r"^[\s*_>`-]*Verdict:\s*(?:YES\b|NO:\s*\S.*,\s*checked with\s+\S)", re.M)
# The class is a label that opens a line ("money:", "needs access:"); the bare word in a sentence does not count.
CLASS = re.compile(r"^[\s*_>`#-]*(?:\d+[.)]\s*)?[*_]*(?:needs\s+)?(?:money|send|irreversible|access|personal fact)[*_]*:", re.M | re.I)
NOT_PROSE = re.compile(r"```.*?(?:```|\Z)|`[^`\n]*`|\"[^\"\n]*\"|https?://[^\s)]+"
                       r"|\*\*[^*\n]*\?\*\*(?=\s+(?:Yes|No)\.)", re.S)  # last: a restated question, answered
QUESTION = re.compile(
    r"\?(?=[\s*_)\]]|$)|\b(?:want me to|should i|shall i|which do you prefer|tell me (?:which|if|whether)|let me know"
    r"|say (?:the word|if you)|if you(?:'d)? (?:want|like|prefer), i)\b", re.I)
CLOSING_LINES = 3
TAIL_BYTES = 8_000_000
ASK = ("This turn changed files or shipped code, and its closing message has no verdict line. End with exactly one of: "
       "`Verdict: YES` if the outcome works on the real path, or `Verdict: NO: <blocker>, checked with <command>`. "
       "If there is no real blocker, keep working instead of writing NO. Do not repeat your summary.")
CLASS_ASK = ("This turn ends with a question to the founder. Decide it and carry on, or name the class. Anything "
             "reversible is yours: pick the best option, do it and say what you picked. Only money, send (as him), "
             "irreversible (data), access (you lack) or a personal fact is his: start the line with that label, for "
             "example `access: <the one action he takes>`, and file it with `tracker block ... --needs founder` when "
             "there is a task. Do not repeat your summary.")


def asks_founder(text, app_ask):
    """True when the turn closes on a question that opens no line with an ask class."""
    prose, app_ask = NOT_PROSE.sub(" ", text), str(app_ask or "")
    if CLASS.search(prose) or CLASS.search(app_ask):
        return False
    lines = [l for l in prose.splitlines() if l.strip() and not re.match(r"[\s*_>`-]*Verdict:", l)]
    return bool(app_ask.strip()) or any(QUESTION.search(l) for l in lines[-CLOSING_LINES:])


def turn_rows(path):
    """Transcript rows of the current turn, newest first: everything after the last prompt that was not a tool result."""
    with open(path, "rb") as f:
        f.seek(0, os.SEEK_END)
        f.seek(max(0, f.tell() - TAIL_BYTES))
        lines = f.read().splitlines()
    for line in reversed(lines):
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if row.get("isSidechain"):
            continue
        content = (row.get("message") or {}).get("content")
        if row.get("type") == "user" and not row.get("isMeta"):
            if not (isinstance(content, list) and any(b.get("type") == "tool_result" for b in content if isinstance(b, dict))):
                return
        if row.get("type") == "assistant" and isinstance(content, list):
            yield content


def worked(blocks):
    for b in blocks:
        if isinstance(b, dict) and b.get("type") == "tool_use":
            if b.get("name") in EDIT_TOOLS:
                return True
            if b.get("name") == "Bash" and SHIP.search(str((b.get("input") or {}).get("command", ""))):
                return True
    return False


def app_question(blocks):
    for b in blocks:
        if isinstance(b, dict) and b.get("type") == "tool_use" and b.get("name") == "mcp__ccd_turn__wrap_up":
            return (b.get("input") or {}).get("ask") or ""
    return ""


def reasons(data):
    text, did_work, app_ask = data.get("last_assistant_message") or "", False, ""
    for blocks in turn_rows(data["transcript_path"]):
        did_work = did_work or worked(blocks)
        app_ask = app_ask or app_question(blocks)
        if not text:
            text = "\n".join(b.get("text", "") for b in blocks if isinstance(b, dict) and b.get("type") == "text")
    out = [ASK] if did_work and not VERDICT.search(text) else []
    return out + ([CLASS_ASK] if asks_founder(text, app_ask) else [])


def main():
    try:
        data = json.load(sys.stdin)
        why = [] if data.get("stop_hook_active") else reasons(data)
        if not why:
            return
    except Exception:
        return  # allow-failopen: a hook bug must never trap a session at its end
    sys.stderr.write("\n".join(why) + "\n")
    sys.exit(2)


if __name__ == "__main__":
    main()
