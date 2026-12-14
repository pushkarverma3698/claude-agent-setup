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
pr() { printf '{"number":%s,"title":"%s","body":"## What changed\\nbody %s\\n## How verified\\nx","mergedAt":"%s","baseRefName":"%s","author":{"is_bot":%s}}' "$1" "$2" "$1" "$3" "$4" "$5"; }
case "$*" in
  "pr list -R o/web"*) echo "[$(pr 1 'feat(cart): T-9 save the cart' 2026-12-14T09:00:00Z dev false),$(pr 2 'chore(claim): reserve x' 2026-12-14T09:00:00Z dev false),$(pr 3 'bump dep' 2026-12-14T09:00:00Z dev true),$(pr 4 'too old' 2026-12-13T09:00:00Z dev false),$(pr 5 'release: dev to main' 2026-12-14T11:00:00Z main false),$(pr 6 'fix: (T-8) faster search' 2026-12-14T12:00:00Z dev false)]" ;;
  "pr list"*) echo "[]" ;;
  "run list"*) echo "[{\"name\":\"CI\",\"status\":\"completed\",\"conclusion\":\"failure\",\"createdAt\":\"2026-12-14T11:01:00Z\"},{\"name\":\"Deploy prod\",\"status\":\"completed\",\"conclusion\":\"${FAKE_DEPLOY:-success}\",\"createdAt\":\"2026-12-14T11:02:00Z\"}]" ;;
esac
EOS
printf '#!/bin/bash\ncat >"$FAKE/note"; [ -e "$FAKE/tg_down" ] && echo "no route" || echo sent\n' >"$T/bin/claude-notify"
printf '#!/bin/bash\ncat >"$FAKE/prompt"; cat "$FAKE/answer"\n' >"$T/bin/model"
chmod +x "$T/bin/"*
run() { out=$(env PATH="$T/bin:$PATH" FAKE="$T" ROUTINE_CONF_DIR="$T/conf" DAILY_STATE="$T/st/last" DAILY_NOTIFY="$T/bin/claude-notify" DAILY_MODEL_CMD="$T/bin/model" \
  DAILY_NOW="${NOW:-2026-12-14T15:30:00Z}" "${@:2}" python3 "$HERE/../bin/routine-daily" $1 2>&1); rc=$?; }

echo 'not json' >"$T/answer"; run --dry-run
ok "dry run sends nothing and keeps the window" '[ $rc = 0 ] && [ ! -e "$T/note" ] && [ ! -e "$T/st/last" ]'
ok "no usable answer: cleaned titles, without ids and prefixes" 'grep -qx "• Save the cart" <<<"$out" && grep -qx "• Faster search" <<<"$out"'
ok "claims, bots, releases and PRs before the window are not counted" 'grep -qx "Done: 2 changes" <<<"$out"'
ok "a merge into the production branch is a release with its deploy result" 'grep -qx "Release: web released, and the deploy succeeded" <<<"$out"'
ok "only the named project, and a shared tracker file is read once" '! grep -q OTHER <<<"$out" && [ "$(wc -l <"$T/tracker_calls" | tr -d " ")" = 1 ]'
ok "in progress leaves stale rows out, blocked is listed" 'grep -qx "• Coupons page" <<<"$out" && ! grep -qi "stale build" <<<"$out" && grep -qx "• Pick the bucket" <<<"$out"'
run --dry-run FAKE_DEPLOY=failure
ok "a failed deploy is said" 'grep -q "deploy FAILED" <<<"$out"'

run --dry-run FAKE_DEPLOY=cancelled
ok "a cancelled deploy is not called failed" 'grep -q "deploy ended as cancelled" <<<"$out"'
NOW=2026-12-14T12:05:00Z run --dry-run
ok "a PR merged in the last minutes waits for the next report" 'grep -qx "Done: 1 change" <<<"$out"'
run "--dry-run --since 2026-12-12T00:00:00Z"
ok "a longer window is said" 'grep -q "covers the last 2.6 days" <<<"$out"'

echo 'Here: {"Big Shop":{"done":[{"text":"Shoppers keep their cart.","ids":["web#1"]},{"text":"Invented feature.","ids":["web#99"]},{"text":"Said twice.","ids":["web#1"]}],"doing":"x"}}' >"$T/answer"; run
ok "model wording used; unknown and repeated ids dropped, the rest counted" '[ $rc = 0 ] && grep -qx "• Shoppers keep their cart." "$T/note" && ! grep -qE "Invented|Said twice" "$T/note" && grep -qx "• +1 more" "$T/note"'
ok "the window moves only after it was sent" '[ "$(cat "$T/st/last")" = 2026-12-14T15:20:00Z ]'
NOW=2026-12-15T15:30:00Z run ""
ok "next evening: nothing counted twice" 'grep -qx "Done: nothing new was finished" "$T/note"'
touch "$T/tg_down"; NOW=2026-12-16T15:30:00Z run ""
ok "Telegram down: exit 1, window stays open" '[ $rc = 1 ] && [ "$(cat "$T/st/last")" = 2026-12-15T15:20:00Z ]'
touch "$T/gh_down"; run --dry-run
ok "GitHub down is said, never shown as nothing done" 'grep -q "could not read" <<<"$out" && ! grep -q "nothing new" <<<"$out"'
sed -i.bak '/DAILY_PROJECTS/d' "$T/conf/routines.env"; run ""
ok "no DAILY_PROJECTS: nothing to do, exit 0" '[ $rc = 0 ] && grep -q "not set" <<<"$out"'
exit $fail
