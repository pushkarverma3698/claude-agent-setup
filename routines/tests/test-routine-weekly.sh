#!/bin/bash
# Run: bash routines/tests/test-routine-weekly.sh. routine-weekly against fake tracker, gh and claude-notify. No network.
HERE="$(cd "$(dirname "$0")" && pwd)"; T=$(mktemp -d); trap 'rm -rf "$T"' EXIT; fail=0
mkdir -p "$T/bin" "$T/conf"
ok() { if eval "$2"; then echo "ok   $1"; else echo "FAIL $1"; echo "$out" | sed 's/^/     /'; fail=1; fi; }
printf 'TRACKER_REPO=o/t\nTRACKER_PATH=a.csv\nCODE_REPO=o/a\nPAUSED=0\n' >"$T/conf/alpha.conf"
printf 'TRACKER_REPO=o/t\nTRACKER_PATH=b.csv\nCODE_REPO=o/b\nPAUSED=1\n' >"$T/conf/paused.conf"
printf 'SCHEDULE=x\n' >"$T/conf/notracker.conf"
cat >"$T/bin/tracker" <<'EOS'
#!/bin/bash
cat <<J
[{"task":"T-1","title":"done now","status":"Done","updated":"2026-12-07T10:00Z"},
 {"task":"T-2","title":"done last week","status":"Done","updated":"2026-11-28T10:00Z"},
 {"task":"T-3","title":"old","status":"Done","updated":"2026-10-01T10:00Z"},
 {"task":"T-4","title":"Pick the S3 bucket","status":"Blocked","asked":"2026-12-01T00:00Z","updated":"2026-12-07T00:00Z"},
 {"task":"T-5","title":"newer ask","status":"Blocked","asked":"2026-12-06T00:00Z"}]
J
EOS
cat >"$T/bin/gh" <<'EOS'
#!/bin/bash
case "$*" in *"merged:>="*) echo 4 ;; *) echo 7 ;; esac
EOS
cat >"$T/bin/claude-notify" <<'EOS'
#!/bin/bash
k=none; [ "${1:-}" = --kind ] && { k=$2; shift 2; }
printf '%s' "$k" >"$FAKE_NOTE.kind"
printf '%s' "$1" >"$FAKE_NOTE"; echo "${FAKE_NOTIFY_ANS:-sent}"
EOS
chmod +x "$T/bin/"*
run() { out=$(PATH="$T/bin:$PATH" FAKE_NOTE="$T/note" WEEKLY_NO_SUDO=1 ROUTINE_CONF_DIR="$T/conf" WEEKLY_NOW=$(date -u -d 2026-12-08T01:30:00Z +%s) bash "$HERE/../bin/routine-weekly" "$@" 2>&1); rc=$?; }
run --dry-run
ok "dry-run exit 0, nothing sent" '[ $rc = 0 ] && [ ! -f "$T/note" ]'
ok "project line: merged this/last week, Done this/last week, blocked with oldest age" 'grep -qx "alpha: 4 PRs merged (last week 7), 1 rows Done (1), 2 blocked on you (oldest 7d)" <<<"$out"'
ok "paused and tracker-less confs skipped" '! grep -qE "^(paused|notracker):" <<<"$out"'
ok "oldest ask first, one question" '[ "$(grep -c "^Question:" <<<"$out")" = 1 ] && grep -q "^- alpha T-4: Pick the S3 bucket (7d)" <<<"$out" && grep -q "Question: alpha T-4: Pick the S3 bucket?" <<<"$out"'
ok "at most 15 lines" '[ "$(wc -l <<<"$out")" -le 15 ]'
run
ok "send: one Telegram (--kind digest)" '[ $rc = 0 ] && grep -q "^Weekly review" "$T/note" && [ "$(cat "$T/note.kind")" = digest ]'
FAKE_NOTIFY_ANS=logged run
ok "logged accepted as delivered" '[ $rc = 0 ]'

# Score changes ("what changed most"): at most 3 lines, omitted when nothing changed.
cat >"$T/bin/runs" <<'EOS'
#!/bin/bash
if [ "${FAKE_SCORE_MODE:-none}" = none ]; then echo '[]'; exit 0; fi
case "$*" in
  *"--before 7d"*)
    cat <<'J'
[{"harness":"claude","model":"model-a","step":"build","first_time_pass":3,"send_backs":0,"faults":0},
 {"harness":"agy","model":"model-b","step":"review","first_time_pass":null,"send_backs":1,"faults":0},
 {"harness":"claude","model":"model-c","step":"build","first_time_pass":1,"send_backs":0,"faults":0}]
J
    ;;
  *)
    cat <<'J'
[{"harness":"claude","model":"model-a","step":"build","first_time_pass":1,"send_backs":3,"faults":0},
 {"harness":"agy","model":"model-b","step":"review","first_time_pass":null,"send_backs":2,"faults":2},
 {"harness":"claude","model":"model-c","step":"build","first_time_pass":2,"send_backs":0,"faults":0}]
J
    ;;
esac
EOS
chmod +x "$T/bin/runs"
FAKE_SCORE_MODE=none run --dry-run
ok "no score changes: Changed lines omitted" '! grep -q "^Changed:" <<<"$out"'
FAKE_SCORE_MODE=changed run --dry-run
ok "score changes: at most 3 Changed lines" '[ "$(grep -c "^Changed:" <<<"$out")" -eq 3 ]'
ok "score changes: biggest deltas first" 'grep -q "claude/model-a build send-backs 0 -> 3 (+3)" <<<"$out" && grep -q "claude/model-a build first-time pass 3 -> 1 (-2)" <<<"$out" && grep -q "agy/model-b review faults 0 -> 2 (+2)" <<<"$out"'
ok "score changes: total still at most 15 lines" '[ "$(wc -l <<<"$out")" -le 15 ]'
exit $fail
