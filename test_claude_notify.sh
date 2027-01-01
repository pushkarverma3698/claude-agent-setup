#!/bin/bash
# Run: ./test_claude_notify.sh   (no network, no tokens). Exit 0 = all cases pass.
cd "$(dirname "$0")" || exit 1
CLAUDE_NOTIFY_LIB=1 . ./claude-notify
# those cases test sending, not the answered filter (test_notify_answered.py does): keep the real tracker out of them
export CLAUDE_NOTIFY_NO_FILTER=1
T=$(mktemp -d); trap 'rm -r "$T"' EXIT
fail=0
ok() { echo "ok   $1"; }
bad() { echo "FAIL $1: $2"; fail=1; }
eq() { [ "$2" = "$3" ] && ok "$1" || bad "$1" "got [$2] want [$3]"; }

eq "escape & < >" "$(notify_escape 'a<b> & c')" 'a&lt;b&gt; &amp; c'
eq "escape no double-order (&lt; stays escaped once)" "$(notify_escape '&lt;')" '&amp;lt;'
eq "escape plain text unchanged" "$(notify_escape 'hello world')" 'hello world'
eq "escape keeps newlines" "$(notify_escape $'a<\nb>')" $'a&lt;\nb&gt;'

# Splitter: short text -> one part, unchanged
printf '%s' '<b>hi</b>' | notify_split "$T/s1" 4000
eq "short: one part" "$(ls "$T/s1" | wc -l | tr -d ' ')" 1
eq "short: unchanged" "$(cat "$T/s1/part.001")" '<b>hi</b>'

# Long: 300 lines of 40 chars, a bold span crossing a line break in the middle
{ for i in $(seq 1 150); do echo "line $i xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx"; done
  echo '<b>bold start'; for i in $(seq 1 150); do echo "more $i yyyyyyyyyyyyyyyyyyyyyyyyyyyyyyyyyyyy"; done; echo 'end</b>'; } >"$T/long.txt"
notify_split "$T/s2" 4000 <"$T/long.txt"
n=$(ls "$T/s2" | wc -l | tr -d ' ')
[ "$n" -ge 2 ] && ok "long: split into $n parts" || bad "long: parts" "$n"
over=0; for f in "$T"/s2/part.*; do [ "$(python3 -c 'import sys;print(len(open(sys.argv[1],encoding="utf-8").read()))' "$f")" -le 4096 ] || over=1; done
eq "long: every part <= 4096" "$over" 0
cat "$T"/s2/part.* >"$T/joined"
# every part must have balanced <b> tags
unbal=0; for f in "$T"/s2/part.*; do o=$(grep -o '<b>' "$f" | wc -l); c=$(grep -o '</b>' "$f" | wc -l); [ "$o" = "$c" ] || unbal=1; done
eq "long: tags balanced per part" "$unbal" 0
# parts end at line breaks: stripped text of all parts, with added tags removed, equals the original lines
python3 - "$T/s2" "$T/long.txt" <<'PY' && ok "long: no line is cut" || bad "long: line cut" "see diff"
import sys,glob,re
parts=[open(f,encoding="utf-8").read() for f in sorted(glob.glob(sys.argv[1]+"/part.*"))]
orig=open(sys.argv[2],encoding="utf-8").read().rstrip("\n").split("\n")
got=[]
for p in parts: got+=[re.sub(r"</?b>","",l) for l in p.split("\n")]
want=[re.sub(r"</?b>","",l) for l in orig]
sys.exit(0 if [g for g in got if g]==[w for w in want if w] else 1)
PY

# One huge single line with tags: never cut inside a tag or entity
python3 -c 'print(("word <a href=\"https://x.test/p\">link</a> &amp; "*400))' >"$T/oneline.txt"
notify_split "$T/s3" 4000 <"$T/oneline.txt"
bad_tag=0; for f in "$T"/s3/part.*; do python3 - "$f" <<'PY' || bad_tag=1
import sys,re
s=open(sys.argv[1],encoding="utf-8").read()
# every '<' closes with '>' and every '&' ends in ';' before the next space
sys.exit(1 if re.search(r"<[^>]*$",s) or re.search(r"&[a-z]*$",s.rstrip("\n")) or re.search(r"^[^<]*>",s) else 0)
PY
done
eq "oneline: no cut tag/entity" "$bad_tag" 0
[ "$(ls "$T/s3" | wc -l)" -ge 2 ] && ok "oneline: split" || bad "oneline" "not split"

# Buttons
printf 'Open PR|https://github.com/o/r/pull/1\nDocs|https://x.test/d\n\nSecond row|https://x.test/2\n' >"$T/b.txt"
eq "buttons json" "$(notify_buttons_json "$T/b.txt")" \
 '{"inline_keyboard":[[{"text":"Open PR","url":"https://github.com/o/r/pull/1"},{"text":"Docs","url":"https://x.test/d"}],[{"text":"Second row","url":"https://x.test/2"}]]}'
printf 'bad line no pipe\n' >"$T/b2.txt"
eq "buttons: invalid line skipped -> empty" "$(notify_buttons_json "$T/b2.txt")" ""
printf 'X|javascript:alert(1)\n' >"$T/b3.txt"
eq "buttons: non-http url rejected" "$(notify_buttons_json "$T/b3.txt")" ""

# Options that are not text never reach Telegram (no env file is read before they exit)
eq "--help prints usage" "$(./claude-notify --help 2>&1 | head -1)" 'claude-notify [--html] [--buttons <file>] [--file <path>] "<text>"   (or the text on stdin)'
eq "-h prints usage" "$(./claude-notify -h 2>&1 | head -1)" 'claude-notify [--html] [--buttons <file>] [--file <path>] "<text>"   (or the text on stdin)'
eq "unknown option: nothing sent" "$(./claude-notify --bogus x 2>&1)" 'claude-notify: unknown option --bogus (nothing sent; see claude-notify --help)'

# Send log (2026-11-30): one JSON line per message in $TELEGRAM_LOG_DIR/notify-<user>.jsonl, with a fake curl (no network).
mkdir -p "$T/bin" "$T/log"
printf '#!/bin/bash\ncat >/dev/null; [ -e "%s/refuse" ] && echo "{\\"ok\\":false,\\"description\\":\\"Bad Request\\"}" || echo "{\\"ok\\":true}"\n' "$T" >"$T/bin/curl"; chmod +x "$T/bin/curl"
printf 'TELEGRAM_BOT_TOKEN=tok123\nTELEGRAM_CHAT_ID=42\n' >"$T/env"
L="$T/log/notify-$(id -un).jsonl"
lastf() { python3 -c 'import sys,json; r=json.loads(open(sys.argv[1]).read().splitlines()[-1]); print(r.get(sys.argv[2]))' "$L" "$1"; }
out=$(PATH="$T/bin:$PATH" TELEGRAM_LOG_DIR="$T/log" CLAUDE_NOTIFY_ENV="$T/env" CLAUDE_NOTIFY_SRC=routine:demo ./claude-notify --kind digest 'hello <b>x</b>' 2>&1)
eq "log: stdout still just sent" "$out" sent
eq "log: one line" "$(wc -l <"$L" | tr -d ' ')" 1
eq "log: text kept whole" "$(lastf text)" 'hello <b>x</b>'
eq "log: src from CLAUDE_NOTIFY_SRC" "$(lastf src)" routine:demo
eq "log: sent count" "$(lastf sent)/$(lastf parts)" 1/1
eq "log: repo from cwd" "$(lastf repo)" "$(basename "$(git rev-parse --show-toplevel)")"
eq "log: file is 0640" "$(python3 -c 'import os,sys;print(oct(os.stat(sys.argv[1]).st_mode&0o777))' "$L")" 0o640
printf 'Open|https://x.test/1\n' >"$T/b4.txt"
( unset CLAUDE_NOTIFY_SRC; PATH="$T/bin:$PATH" TELEGRAM_LOG_DIR="$T/log" CLAUDE_NOTIFY_ENV="$T/env" CLAUDECODE=1 ./claude-notify --kind digest --html --buttons "$T/b4.txt" 'a<b>b</b>' >/dev/null 2>&1 )
eq "log: session src inside Claude" "$(lastf src)" session
eq "log: html flag" "$(lastf html)" True
eq "log: buttons kept" "$(lastf buttons)" "[['Open', 'https://x.test/1']]"
printf '#!/bin/bash\ncat >"%s/cfg"; printf "%%s\\n" "$@" >"%s/args"; echo "{\\"ok\\":true}"\n' "$T" "$T" >"$T/bin/curl"
echo pdf >"$T/a report.pdf"
out=$(PATH="$T/bin:$PATH" TELEGRAM_LOG_DIR="$T/log" CLAUDE_NOTIFY_ENV="$T/env" ./claude-notify --kind digest --file "$T/a report.pdf" 'the caption' 2>&1)
eq "file: sent as one document" "$out/$(grep -c sendDocument "$T/cfg")" sent/1
eq "file: caption and path" "$(grep -E '^(caption|document)=' "$T/args" | tr '\n' ' ')" "caption=the caption document=@\"$T/a report.pdf\" "
eq "file: token not in the arguments" "$(grep -c tok123 "$T/args")" 0
eq "file: unreadable file sends nothing" "$(PATH="$T/bin:$PATH" CLAUDE_NOTIFY_ENV="$T/env" ./claude-notify --kind digest --file "$T/nope.pdf" x 2>/dev/null)" ""
printf '#!/bin/bash\ncat >/dev/null; [ -e "%s/refuse" ] && echo "{\\"ok\\":false,\\"description\\":\\"Bad Request\\"}" || echo "{\\"ok\\":true}"\n' "$T" >"$T/bin/curl"
: >"$T/refuse"
out=$(PATH="$T/bin:$PATH" TELEGRAM_LOG_DIR="$T/log" CLAUDE_NOTIFY_ENV="$T/env" ./claude-notify --kind digest 'refused one' 2>/dev/null)
eq "log: refused send prints nothing" "$out" ""
eq "log: refused send logged unsent" "$(lastf sent)/$(lastf parts)" 0/1
case "$(lastf error)" in *"Bad Request"*) ok "log: refusal reason kept";; *) bad "log: refusal reason" "$(lastf error)";; esac
case "$(cat "$L")" in *tok123*) bad "log: token leaked" "token in log";; *) ok "log: token never logged";; esac
rm -f "$T/refuse"
PATH="$T/bin:$PATH" TELEGRAM_LOG_DIR="$T/log" CLAUDE_NOTIFY_ENV="$T/missing" ./claude-notify --kind digest 'no env' >/dev/null 2>&1
eq "log: missing env still logged" "$(lastf text)|$(lastf sent)" "no env|0"
long=$(python3 -c 'print("y"*5000)')
PATH="$T/bin:$PATH" TELEGRAM_LOG_DIR="$T/log" CLAUDE_NOTIFY_ENV="$T/env" ./claude-notify --kind digest "$long" >/dev/null 2>&1
eq "log: long message is one line, two parts" "$(lastf parts)/$(lastf sent)/$(lastf text | wc -c | tr -d ' ')" 2/2/5001
TELEGRAM_LOG_MAX_BYTES=10 PATH="$T/bin:$PATH" TELEGRAM_LOG_DIR="$T/log" CLAUDE_NOTIFY_ENV="$T/env" ./claude-notify --kind digest 'after rotate' >/dev/null 2>&1
eq "log: rotates past the cap" "$(wc -l <"$L" | tr -d ' ')|$( [ -s "$L.1" ] && echo kept)" "1|kept"
out=$(PATH="$T/bin:$PATH" TELEGRAM_LOG_DIR="$T/nope" CLAUDE_NOTIFY_ENV="$T/env" ./claude-notify --kind digest 'no log dir' 2>&1)
eq "log: missing log folder changes nothing" "$out" sent

# T-178: silent by default (--kind alert|digest|log, quiet hours, --urgent, --flush)
help_txt=$(./claude-notify --help 2>&1)
case "$help_txt" in *--kind*alert*digest*log*) ok "--help names the kinds";; *) bad "--help names the kinds" "$help_txt";; esac

mkdir -p "$T/klog" "$T/q"
LK="$T/klog/notify-$(id -un).jsonl"
klast() { python3 -c 'import sys,json; r=json.loads(open(sys.argv[1]).read().splitlines()[-1]); print(r.get(sys.argv[2]))' "$LK" "$1"; }
ist_epoch() { python3 -c 'import datetime,sys; from zoneinfo import ZoneInfo; y,m,d,H,M=[int(x) for x in sys.argv[1:6]]; print(int(datetime.datetime(y,m,d,H,M,tzinfo=ZoneInfo("Asia/Kolkata")).timestamp()))' "$@"; }
t_0659=$(ist_epoch 2026 6 15 6 59)
t_0700=$(ist_epoch 2026 6 15 7 0)
t_2259=$(ist_epoch 2026 6 15 22 59)
t_2300=$(ist_epoch 2026 6 15 23 0)

# Fake curl that records every call (args + text) and supports refusal via $T/krefuse
cat >"$T/bin/curl" <<EOS
#!/bin/bash
cat >/dev/null
printf '%s\n' "\$*" >>"$T/curl.calls"
[ -e "$T/krefuse" ] && echo '{"ok":false,"description":"Refused"}' || echo '{"ok":true}'
EOS
chmod +x "$T/bin/curl"
run_n() { PATH="$T/bin:$PATH" TELEGRAM_LOG_DIR="$T/klog" CLAUDE_NOTIFY_ENV="$T/env" CLAUDE_NOTIFY_QUEUE="$T/q" CLAUDE_NOTIFY_TZ=Asia/Kolkata ./claude-notify "$@"; }

# No kind = log: not sent, prints logged, kind=log, sent=0, no error
rm -f "$T/curl.calls"
out=$(run_n 'silent default' 2>&1)
eq "no kind: prints logged" "$out" logged
eq "no kind: curl not called" "$([ -e "$T/curl.calls" ] && wc -l <"$T/curl.calls" | tr -d ' ' || echo 0)" 0
eq "no kind: logged with kind=log, sent=0, no error" "$(klast kind)|$(klast sent)|$(klast error)" "log|0|None"

# Explicit --kind log
out=$(run_n --kind log 'explicit log' 2>&1)
eq "kind log: prints logged" "$out" logged
eq "kind log: curl not called" "$([ -e "$T/curl.calls" ] && wc -l <"$T/curl.calls" | tr -d ' ' || echo 0)" 0
eq "kind log: logged with kind=log, sent=0, no error" "$(klast kind)|$(klast sent)|$(klast error)" "log|0|None"

# --kind digest: sent at any hour (even 23:00 IST)
out=$(CLAUDE_NOTIFY_NOW=$t_2300 run_n --kind digest 'daily digest' 2>&1)
eq "kind digest at 23:00 IST: sent now" "$out" sent
eq "kind digest: logged with kind=digest, sent=1" "$(klast kind)|$(klast sent)" "digest|1"

# --kind alert at 22:59, 23:00, 06:59, 07:00 IST
rm -f "$T/curl.calls" "$T/q"/*.json
out=$(CLAUDE_NOTIFY_NOW=$t_2259 run_n --kind alert 'at 22:59' 2>&1)
eq "alert at 22:59 IST: sent" "$out" sent
eq "alert at 22:59 IST: logged kind=alert, sent=1" "$(klast kind)|$(klast sent)" "alert|1"

out=$(CLAUDE_NOTIFY_NOW=$t_2300 run_n --kind alert 'at 23:00' 2>&1)
eq "alert at 23:00 IST: queued" "$out" queued
eq "alert at 23:00 IST: one file in queue" "$(ls "$T/q"/*.json 2>/dev/null | wc -l | tr -d ' ')" 1

out=$(CLAUDE_NOTIFY_NOW=$t_0659 run_n --kind alert 'at 06:59' 2>&1)
eq "alert at 06:59 IST: queued" "$out" queued
eq "alert at 06:59 IST: two files in queue" "$(ls "$T/q"/*.json 2>/dev/null | wc -l | tr -d ' ')" 2

out=$(CLAUDE_NOTIFY_NOW=$t_0700 run_n --kind alert 'at 07:00' 2>&1)
eq "alert at 07:00 IST: sent" "$out" sent
eq "alert at 07:00 IST: curl called twice (22:59 and 07:00 only)" "$(wc -l <"$T/curl.calls" | tr -d ' ')" 2

# --urgent with alert sends at 23:00 IST
out=$(CLAUDE_NOTIFY_NOW=$t_2300 run_n --kind alert --urgent 'wake up' 2>&1)
eq "alert --urgent at 23:00 IST: sent" "$out" sent

# Queue then flush: outside hours does nothing; inside hours sends oldest first, dedupes same text, keeps --html & --buttons
rm -f "$T/curl.calls" "$T/q"/*.json
printf 'View|https://x.test/view\n' >"$T/qbtn.txt"
CLAUDE_NOTIFY_NOW=$((t_2300 + 10)) run_n --kind alert --html --buttons "$T/qbtn.txt" '<b>first</b>' >/dev/null 2>&1
CLAUDE_NOTIFY_NOW=$((t_2300 + 20)) run_n --kind alert '<b>first</b>' >/dev/null 2>&1
CLAUDE_NOTIFY_NOW=$((t_2300 + 30)) run_n --kind alert 'second' >/dev/null 2>&1
eq "queue holds 3 files before flush" "$(ls "$T/q"/*.json 2>/dev/null | wc -l | tr -d ' ')" 3
CLAUDE_NOTIFY_NOW=$t_0659 run_n --flush >/dev/null 2>&1
eq "flush outside hours: sends nothing, keeps files" "$([ -e "$T/curl.calls" ] && wc -l <"$T/curl.calls" | tr -d ' ' || echo 0)|$(ls "$T/q"/*.json 2>/dev/null | wc -l | tr -d ' ')" "0|3"
out=$(CLAUDE_NOTIFY_NOW=$t_0700 run_n --flush 2>&1)
eq "flush inside hours: sends 2 unique alerts" "$(wc -l <"$T/curl.calls" | tr -d ' ')" 2
eq "flush inside hours: queue emptied" "$(ls "$T/q"/*.json 2>/dev/null | wc -l | tr -d ' ')" 0
eq "flush: oldest first" "$(head -1 "$T/curl.calls" | grep -c '<b>first</b>')/$(tail -1 "$T/curl.calls" | grep -c 'second')" "1/1"
eq "flush: keeps --html and --buttons" "$(head -1 "$T/curl.calls" | grep -c 'parse_mode=HTML')/$(head -1 "$T/curl.calls" | grep -c 'inline_keyboard')" "1/1"

# Flush twice: second flush sends nothing
CLAUDE_NOTIFY_NOW=$t_0700 run_n --flush >/dev/null 2>&1
eq "flush twice: no second send" "$(wc -l <"$T/curl.calls" | tr -d ' ')" 2

# Two concurrent flushes must not send twice (flock / fcntl.flock)
rm -f "$T/curl.calls" "$T/q"/*.json
CLAUDE_NOTIFY_NOW=$t_2300 run_n --kind alert 'once only' >/dev/null 2>&1
cat >"$T/bin/curl" <<EOS
#!/bin/bash
cat >/dev/null
sleep 0.3
printf '%s\n' "\$*" >>"$T/curl.calls"
echo '{"ok":true}'
EOS
chmod +x "$T/bin/curl"
CLAUDE_NOTIFY_NOW=$t_0700 run_n --flush >/dev/null 2>&1 &
p1=$!
CLAUDE_NOTIFY_NOW=$t_0700 run_n --flush >/dev/null 2>&1 &
p2=$!
wait "$p1" "$p2"
eq "two concurrent flushes send once" "$(wc -l <"$T/curl.calls" | tr -d ' ')" 1
cat >"$T/bin/curl" <<EOS
#!/bin/bash
cat >/dev/null
printf '%s\n' "\$*" >>"$T/curl.calls"
[ -e "$T/krefuse" ] && echo '{"ok":false,"description":"Refused"}' || echo '{"ok":true}'
EOS
chmod +x "$T/bin/curl"

# Refused send keeps the queue file, succeeds on next flush
rm -f "$T/curl.calls" "$T/q"/*.json
CLAUDE_NOTIFY_NOW=$t_2300 run_n --kind alert 'retry me' >/dev/null 2>&1
: >"$T/krefuse"
CLAUDE_NOTIFY_NOW=$t_0700 run_n --flush >/dev/null 2>&1
eq "refused flush: keeps queue file" "$(ls "$T/q"/*.json 2>/dev/null | wc -l | tr -d ' ')" 1
rm -f "$T/krefuse"
CLAUDE_NOTIFY_NOW=$t_0700 run_n --flush >/dev/null 2>&1
eq "retry flush after recovery: sends and deletes file" "$(ls "$T/q"/*.json 2>/dev/null | wc -l | tr -d ' ')|$(klast sent)" "0|1"

# Unknown kind: stderr warning, treated as alert
rm -f "$T/curl.calls"
out=$(CLAUDE_NOTIFY_NOW=$t_0700 run_n --kind bogus 'loud unknown' 2>"$T/unk.err")
eq "unknown kind: stderr warning" "$(grep -c 'unknown kind' "$T/unk.err")" 1
eq "unknown kind: treated as alert (sent in hours, kind=alert)" "$out|$(klast kind)" "sent|alert"

# A queue this user cannot delete from: flush sends nothing, or the same alert would go out every hour
if [ "$(id -u)" != 0 ]; then
  mkdir -p "$T/lockq"; printf '{"ts":1,"kind":"alert","text":"locked","html":false,"buttons":"","file":"","src":"t"}\n' >"$T/lockq/1.json"; chmod 555 "$T/lockq"; rm -f "$T/curl.calls"
  PATH="$T/bin:$PATH" TELEGRAM_LOG_DIR="$T/klog" CLAUDE_NOTIFY_ENV="$T/env" CLAUDE_NOTIFY_QUEUE="$T/lockq" CLAUDE_NOTIFY_TZ=Asia/Kolkata CLAUDE_NOTIFY_NOW=$t_0700 ./claude-notify --flush >/dev/null 2>&1; rc=$?
  eq "flush of a queue it cannot delete from: nothing sent, exit 1" "$([ -e "$T/curl.calls" ] && echo sent || echo none)/$rc" "none/1"
  chmod 755 "$T/lockq"
fi

# An alert queued by root (routine-autodeploy) must be readable and deletable by the user who flushes
if [ "$(id -u)" != 0 ] && sudo -n true 2>/dev/null; then
  mkdir -p "$T/rootq" "$T/klog-root"; rm -f "$T/curl.calls"
  sudo -n env PATH="$T/bin:$PATH" TELEGRAM_LOG_DIR="$T/klog-root" CLAUDE_NOTIFY_ENV="$T/env" CLAUDE_NOTIFY_QUEUE="$T/rootq/q" CLAUDE_NOTIFY_TZ=Asia/Kolkata CLAUDE_NOTIFY_NOW=$t_2300 ./claude-notify --kind alert "deploy failed" >/dev/null 2>&1
  PATH="$T/bin:$PATH" TELEGRAM_LOG_DIR="$T/klog" CLAUDE_NOTIFY_ENV="$T/env" CLAUDE_NOTIFY_QUEUE="$T/rootq/q" CLAUDE_NOTIFY_TZ=Asia/Kolkata CLAUDE_NOTIFY_NOW=$t_0700 ./claude-notify --flush >/dev/null 2>&1
  eq "alert queued by root: flushed once by the user, queue empty" "$(grep -c 'deploy failed' "$T/curl.calls" 2>/dev/null)|$(ls "$T/rootq/q"/*.json 2>/dev/null | wc -l | tr -d ' ')" "1|0"
else echo "SKIP: alert queued by root (needs passwordless sudo)"; fi

# Unwritable queue: alert outside hours sends immediately instead of dropping
mkdir -p "$T/roq"; chmod 555 "$T/roq"
out=$(PATH="$T/bin:$PATH" TELEGRAM_LOG_DIR="$T/klog" CLAUDE_NOTIFY_ENV="$T/env" CLAUDE_NOTIFY_QUEUE="$T/roq" CLAUDE_NOTIFY_TZ=Asia/Kolkata CLAUDE_NOTIFY_NOW=$t_2300 ./claude-notify --kind alert 'no drop' 2>/dev/null)
chmod 755 "$T/roq"
eq "unwritable queue: alert sent now" "$out" sent

# T-180: dq:show callback button and --file with --buttons
printf 'Show my 3 cards|dq:show\n' >"$T/b_dq.txt"
eq "buttons: dq:show callback accepted" "$(notify_buttons_json "$T/b_dq.txt")" \
 '{"inline_keyboard":[[{"text":"Show my 3 cards","callback_data":"dq:show"}]]}'
printf 'Other|dq:other\n' >"$T/b_dq_bad.txt"
eq "buttons: other callback refused" "$(notify_buttons_json "$T/b_dq_bad.txt")" ""
printf 'Extra|dq:show:1\n' >"$T/b_dq_bad2.txt"
eq "buttons: callback with extra suffix refused" "$(notify_buttons_json "$T/b_dq_bad2.txt")" ""

printf '#!/bin/bash\ncat >"%s/fcfg"; printf "%%s\\n" "$@" >"%s/fargs"; echo "{\\"ok\\":true}"\n' "$T" "$T" >"$T/bin/curl"
chmod +x "$T/bin/curl"
echo pdf >"$T/doc.pdf"
out=$(PATH="$T/bin:$PATH" TELEGRAM_LOG_DIR="$T/klog" CLAUDE_NOTIFY_ENV="$T/env" ./claude-notify --kind digest --file "$T/doc.pdf" --buttons "$T/b_dq.txt" 'digest caption' 2>&1)
eq "file with button: sent as document" "$out/$(grep -c sendDocument "$T/fcfg")" sent/1
eq "file with button: reply_markup passed" "$(grep -c '^reply_markup={"inline_keyboard":\[\[{"text":"Show my 3 cards","callback_data":"dq:show"}\]\]}$' "$T/fargs")" 1
out=$(PATH="$T/bin:$PATH" TELEGRAM_LOG_DIR="$T/klog" CLAUDE_NOTIFY_ENV="$T/env" ./claude-notify --kind digest --file "$T/doc.pdf" 'plain caption' 2>&1)
eq "file without button: unchanged (no reply_markup)" "$out/$(grep -c sendDocument "$T/fcfg")/$(grep -c '^reply_markup=' "$T/fargs")" sent/1/0
out=$(PATH="$T/bin:$PATH" TELEGRAM_LOG_DIR="$T/klog" CLAUDE_NOTIFY_ENV="$T/env" ./claude-notify --kind digest --html --file "$T/doc.pdf" 'html caption' 2>&1)
eq "file with --html: no parse_mode added" "$out/$(grep -c 'parse_mode' "$T/fargs")" sent/0

# T-130: unreadable env file re-execs through sudo -n -u claude-agent; refused sudo prints NOT DELIVERED with reason and exits 0
mkdir -p "$T/s_bin" "$T/s_log"
SL="$T/s_log/notify-$(id -un).jsonl"
slast() { python3 -c 'import sys,json; r=json.loads(open(sys.argv[1]).read().splitlines()[-1]); print(r.get(sys.argv[2]))' "$SL" "$1"; }
cat >"$T/s_bin/sudo" <<EOS
#!/bin/bash
printf '%s\n' "\$@" >"$T/sudo.argv"
if [ -e "$T/sudo.refuse" ]; then
  echo "sudo: a password is required" >&2
  exit 1
fi
if [ -e "$T/sudo.inner_fail" ]; then
  echo "claude-notify: NOT DELIVERED: token or chat id missing in $T/missing.env" >&2
  exit 0
fi
echo sent
EOS
chmod +x "$T/s_bin/sudo"

# 1. Unreadable env, non-claude-agent user: exact args and text reach sudo -n -u claude-agent and prints sent
rm -f "$T/sudo.argv" "$T/sudo.refuse" "$T/sudo.inner_fail"
out=$(PATH="$T/s_bin:$PATH" TELEGRAM_LOG_DIR="$T/s_log" CLAUDE_NOTIFY_ME=founderos CLAUDE_NOTIFY_ENV="$T/missing.env" CLAUDE_NOTIFY_SRC=sshd-session CLAUDE_NOTIFY_TZ=Asia/Kolkata CLAUDE_NOTIFY_NOW=$t_0700 ./claude-notify --kind alert "T-130 check" 2>"$T/s.err")
rc=$?
eq "sudo re-exec: exit 0 and prints sent" "$rc/$out" "0/sent"
eq "sudo re-exec: -n -u claude-agent prefix" "$(head -3 "$T/sudo.argv" | tr '\n' ' ')" "-n -u claude-agent "
eq "sudo re-exec: passes REEXEC, SRC, ENV" "$(grep -c '^CLAUDE_NOTIFY_REEXEC=1$' "$T/sudo.argv")/$(grep -c '^CLAUDE_NOTIFY_SRC=sshd-session$' "$T/sudo.argv")/$(grep -c "^CLAUDE_NOTIFY_ENV=$T/missing.env$" "$T/sudo.argv")" "1/1/1"
eq "sudo re-exec: exact kind and text reach sudo" "$(tail -4 "$T/sudo.argv" | tr '\n' '|')" "--kind|alert|--|T-130 check|"

# 2. Optional flags (--html, --urgent, --buttons, --file) and stdin text reach sudo intact
rm -f "$T/sudo.argv"
printf 'Open|https://x.test/1\n' >"$T/s_btn.txt"
echo doc >"$T/s_doc.pdf"
out=$(printf '%s' 'blocked over ssh' | PATH="$T/s_bin:$PATH" TELEGRAM_LOG_DIR="$T/s_log" CLAUDE_NOTIFY_ME=founderos CLAUDE_NOTIFY_ENV="$T/missing.env" CLAUDE_NOTIFY_TZ=Asia/Kolkata CLAUDE_NOTIFY_NOW=$t_2300 ./claude-notify --kind alert --urgent --html --buttons "$T/s_btn.txt" --file "$T/s_doc.pdf" 2>"$T/s.err")
eq "sudo re-exec flags: prints sent" "$out" sent
eq "sudo re-exec flags: preserves all flags and text" "$(grep -c '^--html$' "$T/sudo.argv")/$(grep -c '^--urgent$' "$T/sudo.argv")/$(grep -c "^$T/s_btn.txt$" "$T/sudo.argv")/$(grep -c "^$T/s_doc.pdf$" "$T/sudo.argv")/$(tail -2 "$T/sudo.argv" | tr '\n' '|')" "1/1/1/1/--|blocked over ssh|"

# 3. Unreadable env and sudo -n refused -> prints NOT DELIVERED with reason, exits 0, logs error
rm -f "$T/sudo.argv"
: >"$T/sudo.refuse"
out=$(PATH="$T/s_bin:$PATH" TELEGRAM_LOG_DIR="$T/s_log" CLAUDE_NOTIFY_ME=founderos CLAUDE_NOTIFY_ENV="$T/missing.env" CLAUDE_NOTIFY_TZ=Asia/Kolkata CLAUDE_NOTIFY_NOW=$t_0700 ./claude-notify --kind alert "blocked msg" 2>"$T/s.err")
rc=$?
serr=$(cat "$T/s.err")
eq "sudo refused: exit 0 and empty stdout" "$rc/$out" "0/"
case "$serr" in *"NOT DELIVERED"*"cannot read $T/missing.env"*"a password is required"*) ok "sudo refused: stderr has NOT DELIVERED and reason";; *) bad "sudo refused: stderr" "$serr";; esac
case "$(slast error)" in *"cannot read $T/missing.env"*"a password is required"*) ok "sudo refused: log keeps reason";; *) bad "sudo refused: log error" "$(slast error)";; esac
eq "sudo refused: log marks unsent alert" "$(slast kind)/$(slast sent)/$(slast text)" "alert/0/blocked msg"
rm -f "$T/sudo.refuse"

# 4. Inner claude-notify fails after sudo succeeds (rc 0, empty stdout) -> NOT DELIVERED with inner reason
: >"$T/sudo.inner_fail"
out=$(PATH="$T/s_bin:$PATH" TELEGRAM_LOG_DIR="$T/s_log" CLAUDE_NOTIFY_ME=founderos CLAUDE_NOTIFY_ENV="$T/missing.env" CLAUDE_NOTIFY_TZ=Asia/Kolkata CLAUDE_NOTIFY_NOW=$t_0700 ./claude-notify --kind alert "inner fail" 2>"$T/s.err")
rc=$?
serr=$(cat "$T/s.err")
eq "sudo inner fail: exit 0 and empty stdout" "$rc/$out" "0/"
case "$serr" in *"NOT DELIVERED"*"cannot read $T/missing.env"*"token or chat id missing"*) ok "sudo inner fail: stderr has NOT DELIVERED and reason";; *) bad "sudo inner fail: stderr" "$serr";; esac
rm -f "$T/sudo.inner_fail"

# 5. Guard against recursion: CLAUDE_NOTIFY_REEXEC=1 does not invoke sudo
rm -f "$T/sudo.argv"
out=$(PATH="$T/s_bin:$PATH" TELEGRAM_LOG_DIR="$T/s_log" CLAUDE_NOTIFY_REEXEC=1 CLAUDE_NOTIFY_ME=founderos CLAUDE_NOTIFY_ENV="$T/missing.env" CLAUDE_NOTIFY_TZ=Asia/Kolkata CLAUDE_NOTIFY_NOW=$t_0700 ./claude-notify --kind alert "no loop" 2>"$T/s.err")
rc=$?
serr=$(cat "$T/s.err")
eq "sudo reexec guard: exit 0, empty stdout, sudo not called" "$rc/$out/$([ -e "$T/sudo.argv" ] && echo called || echo skip)" "0//skip"
case "$serr" in *"NOT DELIVERED"*"cannot read $T/missing.env"*) ok "sudo reexec guard: stderr has NOT DELIVERED and cannot read";; *) bad "sudo reexec guard: stderr" "$serr";; esac

# 6. Running as claude-agent does not invoke sudo
rm -f "$T/sudo.argv"
out=$(PATH="$T/s_bin:$PATH" TELEGRAM_LOG_DIR="$T/s_log" CLAUDE_NOTIFY_ME=claude-agent CLAUDE_NOTIFY_ENV="$T/missing.env" CLAUDE_NOTIFY_TZ=Asia/Kolkata CLAUDE_NOTIFY_NOW=$t_0700 ./claude-notify --kind alert "already agent" 2>"$T/s.err")
eq "sudo skipped for claude-agent" "$out/$([ -e "$T/sudo.argv" ] && echo called || echo skip)" "/skip"

# 7. Default --kind (log) does not call sudo even when env is unreadable
rm -f "$T/sudo.argv"
out=$(PATH="$T/s_bin:$PATH" TELEGRAM_LOG_DIR="$T/s_log" CLAUDE_NOTIFY_ME=founderos CLAUDE_NOTIFY_ENV="$T/missing.env" ./claude-notify "quiet log" 2>"$T/s.err")
eq "default kind log: prints logged, sudo not called" "$out/$([ -e "$T/sudo.argv" ] && echo called || echo skip)" "logged/skip"

exit $fail
