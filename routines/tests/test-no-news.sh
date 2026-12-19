#!/bin/bash
# Run: bash routines/tests/test-no-news.sh. T-115: claude-routine sends no Telegram for a print run that built nothing
# (first line is the no-news marker) and ledgers it idle; a start failure notifies only with a known reason or on the 2nd day.
HERE="$(cd "$(dirname "$0")" && pwd)"; BIN="$HERE/../bin/claude-routine"; T=$(mktemp -d); trap 'rm -rf "$T"' EXIT; fail=0
ok() { if eval "$2"; then echo "ok   $1"; else echo "FAIL $1"; fail=1; fi; }
for b in print_report notstarted; do
  sed -n "/^# >>> $b/,/^# <<< $b/p" "$BIN" >"$T/$b.sh"
  [ -s "$T/$b.sh" ] || { echo "FAIL $b block not found in claude-routine"; exit 1; }
done
cat >"$T/notify" <<'EOS'
#!/bin/bash
echo "$*" >>"$FAKE/notify_args"
cat >>"$FAKE/notified"; echo >>"$FAKE/notified"
EOS
chmod +x "$T/notify"
fresh() { FAKE="$T/$1"; export FAKE; mkdir -p "$FAKE"; : >"$FAKE/ledger"; }

# --- print run
pr() { (set -euo pipefail; name=r; ledger_add() { echo "$1|${2:-}" >>"$FAKE/ledger"; }; CLAUDE_NOTIFY_BIN="$T/notify"; . "$T/print_report.sh"; print_report "$1") >"$FAKE/out" 2>&1; PRC=$?; }
fresh nonews; pr "[no-news]"
ok "marker only: exit 0, no claude-notify call" '[ $PRC = 0 ] && [ ! -e "$FAKE/notified" ]'
ok "marker only: ledgered idle" 'grep -q "^idle|" "$FAKE/ledger" && ! grep -q "^done" "$FAKE/ledger"'
fresh nonews2; pr $'\n  [no-news]  \nextra line'
ok "marker as first non-blank line (trailing text allowed): no Telegram" '[ ! -e "$FAKE/notified" ] && grep -q "^idle|" "$FAKE/ledger"'
fresh news; pr $'✅ Built 2 cards\nNeeds you: 0'
ok "a real report is sent and ledgered done" 'grep -q "Built 2 cards" "$FAKE/notified" && grep -q "^done|" "$FAKE/ledger" && grep -qx -- "--kind log" "$FAKE/notify_args"'
fresh mid; pr $'✅ Built it\n[no-news]'
ok "marker not on the first line: still a report" '[ -e "$FAKE/notified" ]'

# --- start failure
nn() { (set -euo pipefail; name=r; L="$T/L-$1"; mkdir -p "$L"; nl=$'\n'; need="" why="boom"; class=${2:-}
  [ "${3:-}" != yesterday ] || : >"$L/r.notstarted-$(date -u -d yesterday +%F 2>/dev/null || date -u -v-1d +%F)"
  notify() { echo "$1" >>"$FAKE/notified"; }; title_of() { echo "$1"; }; now_ist() { echo 00:00; }; logger() { :; }
  once_today() { local m="$L/$name.$1-$(date -u +%F)"; [ ! -e "$m" ] || return 1; rm -f "$L/$name.$1-"*; : >"$m"; }
  . "$T/notstarted.sh"; notstarted_notice 1); }
fresh unk1; nn a "" ; ok "unknown reason, first day: no Telegram" '[ ! -e "$FAKE/notified" ]'
fresh unk2; nn b "" yesterday; ok "unknown reason, 2nd consecutive day: Telegram" 'grep -q "did not start today" "$FAKE/notified"'
fresh known; nn c daemon; ok "known reason (class set), first day: Telegram" 'grep -q "did not start today" "$FAKE/notified"'
fresh again; nn d daemon; : >"$FAKE/notified"; nn d daemon; ok "same day again: still one Telegram (once_today)" '[ ! -s "$FAKE/notified" ]'
exit $fail
