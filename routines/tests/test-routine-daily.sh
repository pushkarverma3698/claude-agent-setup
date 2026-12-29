#!/bin/bash
# Run: bash routines/tests/test-routine-daily.sh. routine-daily against fake tracker, gh, model and claude-notify. No network.
HERE="$(cd "$(dirname "$0")" && pwd)"; T=$(mktemp -d); trap 'rm -rf "$T"' EXIT; fail=0
mkdir -p "$T/bin" "$T/conf"
ok() { if eval "$2"; then echo "ok   $1"; else echo "FAIL $1"; echo "$out" | sed 's/^/     /'; fail=1; fi; }
printf 'TRACKER_REPO=o/t\nTRACKER_PATH=a.csv\nCODE_REPO=o/web\nBASE=dev # comment\nPROD_BRANCH=main\n' >"$T/conf/shop-web.conf"
printf 'TRACKER_REPO=o/t\nTRACKER_PATH=a.csv\nCODE_REPO=o/api\nBASE=dev\nPROD_BRANCH=main\n' >"$T/conf/shop-api.conf"
printf 'TRACKER_REPO=o/t\nTRACKER_PATH=z.csv\nCODE_REPO=o/other\n' >"$T/conf/other.conf"
printf 'NOTIFY_TZ=Asia/Kolkata\nPROJ_shop_web="Big Shop"\nPROJ_shop_api="Big Shop"\nPROJ_other=Other\nDAILY_PROJECTS="Big Shop"\n' >"$T/conf/routines.env"
cat >"$T/bin/tracker" <<'EOS'
#!/bin/bash
echo "$*" >>"$FAKE/tracker_calls"
cat <<J
[{"task":"T-1","title":"feat: coupons page","status":"Building","updated":"2026-12-14T10:00Z"},
 {"task":"T-2","title":"stale build","status":"In review","updated":"2026-11-28T10:00Z"},
 {"task":"T-4","title":"Pick the bucket","status":"Blocked","asked":"2026-12-01T00:00Z","blocker":"needs a storage key"}]
J
EOS
cat >"$T/bin/gh" <<'EOS'
#!/bin/bash
[ ! -e "$FAKE/gh_down" ] || exit 1
pr() { printf '{"number":%s,"title":"%s","body":"## What changed\\nbody %s\\n## How verified\\nx","mergedAt":"%s","baseRefName":"%s","author":{"is_bot":%s},"url":"https://x.test/%s","mergeCommit":{"oid":"c%s"}}' "$1" "$2" "$1" "$3" "$4" "$5" "$1" "$1"; }
case "$*" in
  "pr list -R o/web"*) echo "[$(pr 1 'feat(cart): T-9 save the cart' 2026-12-14T09:00:00Z dev false),$(pr 2 'chore(claim): reserve x' 2026-12-14T09:00:00Z dev false),$(pr 3 'bump dep' 2026-12-14T09:00:00Z dev true),$(pr 4 'too old' 2026-12-13T09:00:00Z dev false),$(pr 5 'release: dev to main' 2026-12-14T11:00:00Z main false),$(pr 6 'fix: (T-8) faster search' 2026-12-14T12:00:00Z dev false)]" ;;
  "pr list"*) echo "[]" ;;
  "api repos/o/web/compare/c1...main"*) echo '{"status":"ahead"}' ;; "api "*) echo '{"status":"diverged"}' ;;
  "run list"*) echo "[{\"name\":\"CI\",\"status\":\"completed\",\"conclusion\":\"failure\",\"createdAt\":\"2026-12-14T11:01:00Z\",\"databaseId\":101},{\"name\":\"Deploy prod\",\"status\":\"completed\",\"conclusion\":\"${FAKE_DEPLOY:-success}\",\"createdAt\":\"2026-12-14T11:02:00Z\",\"databaseId\":102}]" ;;
  "run view 102"*) [ -z "${FAKE_RUN_VIEW_FAIL:-}" ] || exit 1; j='{"jobs":[{"name":"Check deploy configuration","conclusion":"success"},{"name":"Deploy to EC2 Production","conclusion":"success"}]}'; echo "${FAKE_JOBS:-$j}" ;;
esac
EOS
cat >"$T/bin/claude-notify" <<'EOS'
#!/bin/bash
n=0; [ -f "$FAKE/call_n" ] && n=$(cat "$FAKE/call_n"); n=$((n + 1)); echo "$n" >"$FAKE/call_n"
mkdir -p "$FAKE/calls"
cat >"$FAKE/note"; cp "$FAKE/note" "$FAKE/calls/$n.text"
echo "$*" >"$FAKE/note_args"; echo "$*" >"$FAKE/calls/$n.args"
rm -f "$FAKE/note_buttons"
while [ $# -gt 0 ]; do
  case "$1" in
    --kind) echo "$2" >"$FAKE/note_kind"; shift 2 ;;
    --buttons) cp "$2" "$FAKE/note_buttons"; cp "$2" "$FAKE/calls/$n.buttons"; shift 2 ;;
    --file) cp "$2" "$FAKE/sent.pdf"; [ ! -e "$FAKE/pdf_refused" ] || { echo no; exit 0; }; shift 2 ;;
    *) shift ;;
  esac
done
[ -e "$FAKE/tg_down" ] && echo "no route" || echo "${FAKE_NOTIFY_ANS:-sent}"
EOS
cat >"$T/bin/model" <<'EOS'
#!/bin/bash
p=$(cat); case "$p" in *"<changes>"*) cat "$FAKE/words" ;; *) cat "$FAKE/answer" ;; esac
EOS
cat >"$T/bin/chrome" <<'EOS'
#!/bin/bash
[ ! -e "$FAKE/no_pdf" ] || exit 1
for a in "$@"; do case $a in --print-to-pdf=*) out=${a#*=} ;; file://*) page=${a#file://} ;; esac; done
cp "$page" "$FAKE/page.html"; { echo "%PDF-1.4"; cat "$page"; } >"$out"
EOS
echo 'not json' >"$T/words"
chmod +x "$T/bin/"*
run() { rm -rf "$T/calls" "$T/call_n"; out=$(env PATH="$T/bin:$PATH" FAKE="$T" ROUTINE_CONF_DIR="$T/conf" DAILY_STATE="$T/st/last" DAILY_NOTIFY="$T/bin/claude-notify" DAILY_MODEL_CMD="$T/bin/model" DAILY_CHROME="$T/bin/chrome" \
  DECISIONS_DIR="${DECISIONS_DIR:-$T/decisions}" DAILY_NOW="${NOW:-2026-12-14T15:30:00Z}" "${@:2}" python3 "$HERE/../bin/routine-daily" $1 2>&1); rc=$?; }

echo 'not json' >"$T/answer"; run --dry-run
ok "dry run sends nothing and keeps the window" '[ $rc = 0 ] && [ ! -e "$T/note" ] && [ ! -e "$T/st/last" ]'
ok "no usable answer: every change with its cleaned title and kind" 'grep -qx "• Save the cart (live)" <<<"$out" && grep -qx "• Faster search (not released yet)" <<<"$out" && grep -qx "Fixed:" <<<"$out"'
ok "claims, bots, releases and PRs before the window are not counted" 'grep -q "2 changes finished: " <<<"$out"'
ok "live only when the production branch holds it and deployed" 'grep -q "1 live" <<<"$out" && grep -q "1 not released yet" <<<"$out"'
ok "a merge into the production branch is a release with its deploy result" 'grep -qx "Release: web: released, and the deploy succeeded" <<<"$out"'
ok "only the named project, and a shared tracker file is read once" '! grep -q OTHER <<<"$out" && [ "$(wc -l <"$T/tracker_calls" | tr -d " ")" = 1 ]'
ok "in progress leaves stale rows out, blocked is listed" 'grep -qx "• Coupons page" <<<"$out" && ! grep -qi "stale build" <<<"$out" && grep -qx "• Pick the bucket" <<<"$out"'
run --dry-run FAKE_DEPLOY=failure
ok "a failed deploy is said, and nothing is called live" 'grep -q "deploy FAILED" <<<"$out" && ! grep -q "(live)" <<<"$out"'
run --dry-run FAKE_DEPLOY=cancelled
ok "a cancelled deploy is not called failed" 'grep -q "deploy ended as cancelled" <<<"$out"'
run --dry-run FAKE_DEPLOY=success FAKE_JOBS='{"jobs":[{"name":"Check deploy configuration","conclusion":"success"},{"name":"Build and push to GHCR","conclusion":"skipped"},{"name":"Deploy to EC2 Production","conclusion":"skipped"}]}'
ok "a successful deploy run whose deploy job was skipped is waiting for hosting, never live" 'grep -qx "• Save the cart (ready, waiting for hosting)" <<<"$out" && ! grep -q "live" <<<"$out" && grep -qx "Release: web: merged for release; no deploy has run for it" <<<"$out"'
run --dry-run FAKE_DEPLOY=success FAKE_JOBS='{"jobs":[{"name":"Check deploy configuration","conclusion":"success"},{"name":"Build and push to GHCR","conclusion":"success"},{"name":"Deploy to EC2 Production","conclusion":"success"}]}'
ok "a successful deploy run whose deploy job succeeded is live" 'grep -qx "• Save the cart (live)" <<<"$out" && grep -q "1 live" <<<"$out" && grep -qx "Release: web: released, and the deploy succeeded" <<<"$out"'
run --dry-run FAKE_DEPLOY=success FAKE_RUN_VIEW_FAIL=1
ok "a successful deploy run whose jobs cannot be read is not called live" 'grep -qx "• Save the cart (released)" <<<"$out" && ! grep -q "live" <<<"$out" && grep -qx "Release: web: merged for release; I could not check the deploy" <<<"$out"'
NOW=2026-12-14T12:05:00Z run --dry-run
ok "a PR merged in the last minutes waits for the next report" 'grep -q "1 change finished" <<<"$out"'
run "--dry-run --since 2026-12-12T00:00:00Z"
ok "--since moves the start" 'grep -q "From Saturday 12 December" <<<"$out" && grep -q "Too old" <<<"$out"'
run "--dry-run --since Nope=2026-12-12T00:00:00Z"
ok "--since with an unknown project is refused" '[ $rc != 0 ] && grep -q "takes" <<<"$out"'

echo '{"web#1":{"text":"Shoppers <b>keep</b> their cart.","kind":"Behind the scenes"},"web#99":{"text":"Invented feature.","kind":"New"}}' >"$T/words"
echo 'Here: {"Big Shop":{"done":[{"text":"Carts are kept.","ids":["web#1"]},{"text":"Made up.","ids":["web#99"]},{"text":"Search is faster.","ids":["web#6"]}],"doing":"x"}}' >"$T/answer"; run ""
ok "one PDF is sent, with the counts as its caption" '[ $rc = 0 ] && grep -q -- "--file .*Daily-report-2026-12-14.pdf" "$T/note_args" && [ "$(cat "$T/note_kind" 2>/dev/null)" = digest ] && grep -q "Big Shop: 2 changes finished" "$T/note" && [ "$(head -c5 "$T/sent.pdf")" = "%PDF-" ]'
ok "complete: the change the model skipped is there by title" 'grep -q "Faster search" "$T/page.html" && grep -q "https://x.test/6" "$T/page.html"'
ok "the summary marks what is not live" 'grep -q "<li>Carts are kept.</li>" "$T/page.html" && grep -q "Search is faster. (not live yet)" "$T/page.html"'
ok "model wording is escaped, invented ids are dropped" 'grep -q "Shoppers &lt;b&gt;keep&lt;/b&gt; their cart" "$T/page.html" && ! grep -qE "Invented|Made up" "$T/page.html"'
ok "the window moves only after it was sent" '[ "$(cat "$T/st/last")" = 2026-12-14T15:20:00Z ]'
NOW=2026-12-15T15:30:00Z run ""
ok "next evening: nothing counted twice" 'grep -q "Shipped today: nothing new" "$T/note" && grep -q "nothing new was finished" "$T/page.html"'
touch "$T/no_pdf"; run "--since 2026-12-14T00:00:00Z"
ok "no PDF: the complete list goes out as text" '[ $rc = 0 ] && ! grep -q -- --file "$T/note_args" && grep -q "Faster search" "$T/note"'
rm "$T/no_pdf"; touch "$T/pdf_refused"; run "--since 2026-12-14T00:00:00Z"
ok "Telegram refuses the PDF: the list goes out as text" '[ $rc = 0 ] && ! grep -q -- --file "$T/note_args" && grep -q "Faster search" "$T/note"'
echo 2026-12-15T15:20:00Z >"$T/st/last"; touch "$T/tg_down"; NOW=2026-12-16T15:30:00Z run ""
ok "Telegram down: exit 1, window stays open" '[ $rc = 1 ] && [ "$(cat "$T/st/last")" = 2026-12-15T15:20:00Z ]'
rm -f "$T/tg_down" "$T/pdf_refused"; NOW=2026-12-16T15:30:00Z run "" FAKE_NOTIFY_ANS=logged
ok "logged/queued accepted as delivered" '[ $rc = 0 ] && [ "$(cat "$T/st/last")" = 2026-12-16T15:20:00Z ]'
touch "$T/gh_down"; run --dry-run
ok "GitHub down is said, never shown as nothing done" 'grep -q "could not read" <<<"$out" && ! grep -q "nothing new" <<<"$out"'
sed -i.bak '/DAILY_PROJECTS/d' "$T/conf/routines.env"; run ""
ok "no DAILY_PROJECTS: nothing to do, exit 0" '[ $rc = 0 ] && grep -q "not set" <<<"$out"'

# T-180: daily digest with waiting cards, button, and no-PDF path
D="$T/t180"
mkdir -p "$D/conf" "$D/bin" "$D/dec" "$D/st"
printf 'TRACKER_REPO=o/t1\nTRACKER_PATH=p1.csv\nCODE_REPO=o/one\nBASE=dev\nPROD_BRANCH=main\n' >"$D/conf/proj-one.conf"
printf 'TRACKER_REPO=o/t2\nTRACKER_PATH=p2.csv\nCODE_REPO=o/two\nBASE=dev\nPROD_BRANCH=main\n' >"$D/conf/proj-two.conf"
printf 'NOTIFY_TZ=Asia/Kolkata\nPROJ_proj_one="Name One"\nPROJ_proj_two="Name Two"\nDAILY_PROJECTS="Name One,Name Two"\n' >"$D/conf/routines.env"

cat >"$D/bin/gh" <<'EOS'
#!/bin/bash
pr() { printf '{"number":%s,"title":"%s","body":"","mergedAt":"%s","baseRefName":"dev","author":{"is_bot":false},"url":"https://x.test/%s","mergeCommit":{"oid":"c%s"}}' "$1" "$2" "$3" "$1" "$1"; }
case "$*" in
  "pr list -R o/one"*)
    if [ -e "$D/empty_shipped" ]; then echo "[]"; else
      echo "[$(pr 1 'feat: alpha' 2026-12-16T08:00:00Z),$(pr 2 'feat: beta' 2026-12-16T09:00:00Z),$(pr 3 'feat: gamma' 2026-12-16T10:00:00Z),$(pr 4 'fix: delta' 2026-12-16T11:00:00Z)]"
    fi ;;
  "pr list -R o/two"*) echo "[]" ;;
  "pr list"*) echo "[$(pr 10 'feat: work item' 2026-12-16T09:00:00Z)]" ;;
  "api repos/o/one/compare/c4...main"*) echo '{"status":"diverged"}' ;;
  "api "*) echo '{"status":"ahead"}' ;;
  "run list"*) echo '[{"name":"Deploy prod","status":"completed","conclusion":"success","createdAt":"2026-12-16T07:00:00Z","databaseId":201}]' ;;
  "run view 201"*) echo '{"jobs":[{"name":"Deploy prod","conclusion":"success"}]}' ;;
esac
EOS
cat >"$D/bin/tracker" <<'EOS'
#!/bin/bash
if [ -e "$D/no_doing" ]; then echo "[]"; exit 0; fi
n=8; case "$*" in *"proj-two"*) n=7 ;; esac
python3 -c 'import json,sys; n=int(sys.argv[1]); print(json.dumps([{"task":f"T-{i}","title":f"task {i}","status":"Building","updated":"2026-12-16T10:00Z"} for i in range(1,n+1)]))' "$n"
EOS
chmod +x "$D/bin/gh" "$D/bin/tracker"

# 2026-12-16T13:30:00Z = Wed 16 Dec 19:00 IST
NOW_MS=$(python3 -c 'import datetime; print(int(datetime.datetime(2026,12,16,13,30,tzinfo=datetime.timezone.utc).timestamp()*1000))')
run_d() {
  rm -rf "$T/calls" "$T/call_n" "$T/note" "$T/note_args" "$T/note_buttons" "$T/sent.pdf" "$D/st"
  out=$(env PATH="$D/bin:$T/bin:$PATH" D="$D" FAKE="$T" ROUTINE_CONF_DIR="${CONF_OVERRIDE:-$D/conf}" DAILY_STATE="$D/st/last" \
    DAILY_NOTIFY="$T/bin/claude-notify" DAILY_MODEL_CMD="$T/bin/model" DAILY_CHROME="$T/bin/chrome" \
    DECISIONS_DIR="$D/dec" DAILY_NOW="2026-12-16T13:30:00Z" "${@:2}" python3 "$HERE/../bin/routine-daily" $1 2>"$D/err")
  rc=$?
}
digest_only() { python3 -c 'import sys; s=sys.stdin.read(); print(s.split("\n---\n",1)[0])'; }

# 1. Sample: 3 waiting cards (oldest first), 2 extra in feed, word-boundary 45-char cut without trailing . or ? or ..., ages <1h / 9h / 10h, waits on card, total doing=15
python3 - "$D/dec" "$NOW_MS" <<'PY'
import json, os, sys
d, now = sys.argv[1], int(sys.argv[2])
H = 3600 * 1000
cards = {
    "c1": {"status": "open", "at": now - 9 * H, "card": {"project": "proj-two", "label": "All projects", "question": "confirm the GitHub email?"}},
    "c2": {"status": "open", "at": now - 10 * H, "card": {"project": "proj-one", "label": "Job hunt", "question": "make a new token in the portal before tonight please."}},
    "c3": {"status": "open", "at": now - 20 * 60 * 1000, "card": {"project": "other-proj", "label": "Billing", "question": "approve the monthly plan."}},
}
feed = {
    "generatedAt": now,
    "cards": [
        {"id": "c1", "project": "proj-two", "label": "All projects", "question": "confirm the GitHub email?"},
        {"id": "c2", "project": "proj-one", "label": "Job hunt", "question": "make a new token in the portal before tonight please."},
        {"id": "c3", "project": "other-proj", "label": "Billing", "question": "approve the monthly plan."},
        {"id": "f1", "project": "proj-one", "label": "Extra one", "question": "queued one?"},
        {"id": "f2", "project": "proj-two", "label": "Extra two", "question": "queued two?"},
    ],
}
open(os.path.join(d, "cards.json"), "w").write(json.dumps(cards))
open(os.path.join(d, "feed.json"), "w").write(json.dumps(feed))
PY

run_d --dry-run
dig=$(printf '%s\n' "$out" | digest_only)
ok "dry-run prints digest, ---, then full text" '[ $rc = 0 ] && grep -qx -- "---" <<<"$out" && grep -q "^Daily report, Wednesday 16 December" <<<"$out"'
ok "sample: headline, sorted oldest first, 45-char word cut without .? or ellipsis, ages, +2 more, waits on card, fixing 15" '
  want=$(cat <<EOF
Wed 16 Dec · 3 cards wait for you
1. Job hunt: make a new token in the portal before tonight (10h)
2. All projects: confirm the GitHub email (9h)
3. Billing: approve the monthly plan (<1h)
+2 more in line

Shipped today
Name One: 4 changes finished: 3 live, 1 not released yet; waits on card 1
Name Two: nothing new was finished; waits on card 2
Agents are fixing: 15 (in the PDF)
EOF
)
  [ "$dig" = "$want" ]'

# 2. Caption and button passed to the notify stub
run_d ""
ok "caption and button passed to notify stub on PDF send" '
  [ $rc = 0 ] && [ "$(cat "$T/call_n")" = 1 ] &&
  grep -q -- "--file " "$T/calls/1.args" &&
  grep -q -- "--buttons " "$T/calls/1.args" &&
  [ "$(cat "$T/calls/1.buttons")" = "Show my 3 cards|dq:show" ] &&
  [ "$(cat "$T/calls/1.text")" = "$dig" ]'

# 3. No PDF path (Chromium missing)
touch "$T/no_pdf"
run_d ""
ok "no PDF (Chromium missing): digest+button first, then full text, window moves" '
  [ $rc = 0 ] && [ "$(cat "$T/call_n")" = 2 ] &&
  ! grep -q -- "--file" "$T/calls/1.args" &&
  grep -q -- "--buttons " "$T/calls/1.args" &&
  [ "$(cat "$T/calls/1.buttons")" = "Show my 3 cards|dq:show" ] &&
  [ "$(cat "$T/calls/1.text")" = "$dig" ] &&
  ! grep -q -- "--file" "$T/calls/2.args" &&
  ! grep -q -- "--buttons" "$T/calls/2.args" &&
  grep -q "^Daily report, Wednesday 16 December" "$T/calls/2.text" &&
  [ -f "$D/st/last" ]'
rm -f "$T/no_pdf"

# 4. No PDF path (Telegram refuses PDF)
touch "$T/pdf_refused"
run_d ""
ok "no PDF (Telegram refused): digest+button first, then full text, window moves" '
  [ $rc = 0 ] && [ "$(cat "$T/call_n")" = 3 ] &&
  ! grep -q -- "--file" "$T/calls/2.args" &&
  grep -q -- "--buttons " "$T/calls/2.args" &&
  [ "$(cat "$T/calls/2.text")" = "$dig" ] &&
  ! grep -q -- "--buttons" "$T/calls/3.args" &&
  grep -q "^Daily report, Wednesday 16 December" "$T/calls/3.text" &&
  [ -f "$D/st/last" ]'
rm -f "$T/pdf_refused"

# 5. 0 cards (and 0 shipped, 0 doing -> Shipped today: nothing new, no fixing line, no button)
python3 - "$D/dec" "$NOW_MS" <<'PY'
import json, os, sys
d, now = sys.argv[1], int(sys.argv[2])
open(os.path.join(d, "cards.json"), "w").write(json.dumps({
    "c1": {"status": "closed", "at": now - 3600000, "card": {"project": "proj-one", "label": "Done", "question": "already closed?"}},
    "c2": {"status": "saving", "at": now - 3600000, "card": {"project": "proj-one", "label": "Saving", "question": "still saving?"}},
}))
open(os.path.join(d, "feed.json"), "w").write(json.dumps({"generatedAt": now, "cards": []}))
PY
touch "$D/empty_shipped" "$D/no_doing"
run_d ""
ok "0 cards: nothing waits, no button, Shipped today: nothing new, no fixing line" '
  [ $rc = 0 ] && ! grep -q -- "--buttons" "$T/calls/1.args" &&
  want=$(printf "Wed 16 Dec · nothing waits for you\n\nShipped today: nothing new") &&
  [ "$(cat "$T/calls/1.text")" = "$want" ]'
rm -f "$D/empty_shipped" "$D/no_doing"

# 6. 1 card (with >=48h age -> 2d, singular headline and singular button)
python3 - "$D/dec" "$NOW_MS" <<'PY'
import json, os, sys
d, now = sys.argv[1], int(sys.argv[2])
open(os.path.join(d, "cards.json"), "w").write(json.dumps({
    "c1": {"status": "open", "at": now - 50 * 3600 * 1000, "card": {"project": "proj-one", "label": "One", "question": "pick an option?"}},
}))
open(os.path.join(d, "feed.json"), "w").write(json.dumps({"generatedAt": now, "cards": []}))
PY
run_d ""
ok "1 card: singular headline, 2d age, singular Show my card button" '
  [ $rc = 0 ] &&
  grep -qx "Wed 16 Dec · 1 card waits for you" "$T/calls/1.text" &&
  grep -qx "1. One: pick an option (2d)" "$T/calls/1.text" &&
  [ "$(cat "$T/calls/1.buttons")" = "Show my card|dq:show" ]'

# 7. A later card counts, and sentAt wins over at
python3 - "$D/dec" "$NOW_MS" <<'PY'
import json, os, sys
d, now = sys.argv[1], int(sys.argv[2])
H = 3600 * 1000
open(os.path.join(d, "cards.json"), "w").write(json.dumps({
    "c_later": {"status": "later", "sentAt": now - 20 * H, "at": now - 1 * H, "card": {"project": "proj-one", "label": "Later card", "question": "still waiting?"}},
    "c_open": {"status": "open", "at": now - 10 * H, "card": {"project": "proj-one", "label": "Open card", "question": "newer card?"}},
}))
open(os.path.join(d, "feed.json"), "w").write(json.dumps({"generatedAt": now, "cards": []}))
PY
run_d --dry-run
dig=$(printf '%s\n' "$out" | digest_only)
ok "later card counts and sentAt wins over at" '
  grep -qx "Wed 16 Dec · 2 cards wait for you" <<<"$dig" &&
  grep -qx "1. Later card: still waiting (20h)" <<<"$dig" &&
  grep -qx "2. Open card: newer card (10h)" <<<"$dig" &&
  grep -q "; waits on card 1, 2" <<<"$dig"'

# 8. 7 waiting cards -> 5 lines, +2 more in line, button says 7, unshown card does not attach waits-on
python3 - "$D/dec" "$NOW_MS" <<'PY'
import json, os, sys
d, now = sys.argv[1], int(sys.argv[2])
H = 3600 * 1000
cards = {}
for i in range(1, 8):
    proj = "proj-two" if i == 6 else "proj-one"
    cards[f"c{i}"] = {"status": "open", "at": now - (10 - i) * H, "card": {"project": proj, "label": f"Item {i}", "question": f"question {i}?"}}
open(os.path.join(d, "cards.json"), "w").write(json.dumps(cards))
open(os.path.join(d, "feed.json"), "w").write(json.dumps({"generatedAt": now, "cards": []}))
PY
run_d ""
ok "7 waiting: 5 lines shown, +2 more in line, Show my 7 cards, card 6 not referenced" '
  [ $rc = 0 ] &&
  grep -qx "Wed 16 Dec · 7 cards wait for you" "$T/calls/1.text" &&
  grep -qx "5. Item 5: question 5 (5h)" "$T/calls/1.text" &&
  ! grep -q "^6\. " "$T/calls/1.text" &&
  grep -qx "+2 more in line" "$T/calls/1.text" &&
  ! grep -q "Name Two" "$T/calls/1.text" &&
  [ "$(cat "$T/calls/1.buttons")" = "Show my 7 cards|dq:show" ]'

# 9. feed.json alone missing -> cards shown without +N more
python3 - "$D/dec" "$NOW_MS" <<'PY'
import json, os, sys
d, now = sys.argv[1], int(sys.argv[2])
open(os.path.join(d, "cards.json"), "w").write(json.dumps({
    "c1": {"status": "open", "at": now - 3 * 3600 * 1000, "card": {"project": "proj-one", "label": "Solo", "question": "confirm this?"}},
}))
PY
rm -f "$D/dec/feed.json"
run_d ""
ok "feed.json alone missing: cards shown without +N more" '
  [ $rc = 0 ] &&
  grep -qx "Wed 16 Dec · 1 card waits for you" "$T/calls/1.text" &&
  grep -qx "1. Solo: confirm this (3h)" "$T/calls/1.text" &&
  ! grep -q "more in line" "$T/calls/1.text" &&
  [ "$(cat "$T/calls/1.buttons")" = "Show my card|dq:show" ]'

# 10. Both files missing -> headline date only, could not read, never nothing waits, no button
rm -f "$D/dec/cards.json" "$D/dec/feed.json"
run_d ""
ok "files missing: date only, could not read, never nothing waits, no button" '
  [ $rc = 0 ] &&
  [ "$(head -1 "$T/calls/1.text")" = "Wed 16 Dec" ] &&
  grep -qx "I could not read your cards." "$T/calls/1.text" &&
  ! grep -qi "nothing waits" "$T/calls/1.text" &&
  ! grep -q -- "--buttons" "$T/calls/1.args"'

# 11. Broken JSON (cards.json broken, then feed.json broken)
echo '{broken' >"$D/dec/cards.json"
echo '{"generatedAt":0,"cards":[]}' >"$D/dec/feed.json"
run_d ""
ok "broken cards.json: date only, could not read, no button" '
  [ $rc = 0 ] &&
  [ "$(head -1 "$T/calls/1.text")" = "Wed 16 Dec" ] &&
  grep -qx "I could not read your cards." "$T/calls/1.text" &&
  ! grep -q -- "--buttons" "$T/calls/1.args"'

echo '{}' >"$D/dec/cards.json"
echo '{broken' >"$D/dec/feed.json"
run_d ""
ok "broken feed.json: date only, could not read, no button" '
  [ $rc = 0 ] &&
  [ "$(head -1 "$T/calls/1.text")" = "Wed 16 Dec" ] &&
  grep -qx "I could not read your cards." "$T/calls/1.text" &&
  ! grep -q -- "--buttons" "$T/calls/1.args"'

# 12. Long digest stays within 1000 chars and 15 lines, drops whole project lines with +N projects in the PDF
mkdir -p "$D/many_conf"
names=""
for i in $(seq 1 12); do
  printf 'TRACKER_REPO=o/tm%d\nTRACKER_PATH=p%d.csv\nCODE_REPO=o/m%d\nBASE=dev\nPROD_BRANCH=main\n' "$i" "$i" "$i" >"$D/many_conf/p$i.conf"
  printf 'PROJ_p%d="Long Neutral Project Name Number %02d With Extra Words"\n' "$i" "$i" >>"$D/many_conf/routines.env"
  names="${names:+$names,}Long Neutral Project Name Number $(printf '%02d' "$i") With Extra Words"
done
printf 'NOTIFY_TZ=Asia/Kolkata\nDAILY_PROJECTS="%s"\n' "$names" >>"$D/many_conf/routines.env"
python3 - "$D/dec" "$NOW_MS" <<'PY'
import json, os, sys
d, now = sys.argv[1], int(sys.argv[2])
H = 3600 * 1000
cards = {f"c{i}": {"status": "open", "at": now - (10 - i) * H, "card": {"project": f"p{i}", "label": f"Project Label {i}", "question": "a moderately long question to fill up space nicely?"}} for i in range(1, 7)}
open(os.path.join(d, "cards.json"), "w").write(json.dumps(cards))
open(os.path.join(d, "feed.json"), "w").write(json.dumps({"generatedAt": now, "cards": []}))
PY
CONF_OVERRIDE="$D/many_conf" run_d --dry-run
dig=$(printf '%s\n' "$out" | digest_only)
ok "long text: <= 1000 chars, <= 15 lines, drops whole project lines with +N projects in the PDF" '
  python3 - "$dig" <<PY
import re, sys
s = sys.argv[1]
lines = s.splitlines()
assert len(s) <= 1000, f"len={len(s)}"
assert len(lines) <= 15, f"lines={len(lines)}"
m = [l for l in lines if re.fullmatch(r"\+\d+ projects? in the PDF", l)]
assert len(m) == 1, f"missing +N projects line: {lines}"
for l in lines:
    if l.startswith("Long Neutral Project"):
        assert l.endswith("live") or "; waits on card " in l, f"cut line: {l}"
PY'

exit $fail
