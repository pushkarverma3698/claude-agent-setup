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
  "run list"*) echo "[{\"name\":\"CI\",\"status\":\"completed\",\"conclusion\":\"failure\",\"createdAt\":\"2026-12-14T11:01:00Z\"},{\"name\":\"Deploy prod\",\"status\":\"completed\",\"conclusion\":\"${FAKE_DEPLOY:-success}\",\"createdAt\":\"2026-12-14T11:02:00Z\"}]" ;;
esac
EOS
cat >"$T/bin/claude-notify" <<'EOS'
#!/bin/bash
cat >"$FAKE/note"; echo "$*" >"$FAKE/note_args"
while [ $# -gt 0 ]; do
  case "$1" in
    --kind) echo "$2" >"$FAKE/note_kind"; shift 2 ;;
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
run() { out=$(env PATH="$T/bin:$PATH" FAKE="$T" ROUTINE_CONF_DIR="$T/conf" DAILY_STATE="$T/st/last" DAILY_NOTIFY="$T/bin/claude-notify" DAILY_MODEL_CMD="$T/bin/model" DAILY_CHROME="$T/bin/chrome" \
  DAILY_NOW="${NOW:-2026-12-14T15:30:00Z}" "${@:2}" python3 "$HERE/../bin/routine-daily" $1 2>&1); rc=$?; }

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
ok "next evening: nothing counted twice" 'grep -q "nothing new was finished" "$T/note"'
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
exit $fail
