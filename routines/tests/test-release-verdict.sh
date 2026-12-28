#!/bin/bash
# Runs routines/bin/release-verdict against a fake gh. No network, no tokens.
# Usage: bash routines/tests/test-release-verdict.sh
set -uo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
RV="$HERE/../bin/release-verdict"
T=$(mktemp -d); trap 'rm -r -- "$T"' EXIT
fails=0
ok()  { echo "ok   $1"; }
bad() { echo "FAIL $1"; fails=$((fails+1)); }
mkdir -p "$T/bin"

# gh: `pr view` prints $FAKE/pr.json; each POST is logged to $FAKE/posts ("comment" or "status <args>"), the comment body to $FAKE/body.
cat >"$T/bin/gh" <<'EOS'
#!/bin/bash
case "$1 $2" in
  "pr view") cat "$FAKE/pr.json" 2>/dev/null || exit 1 ;;
  "api -X")
    case "$4" in
      */comments) [ ! -f "$FAKE/comment-fail" ] || exit 1; echo comment >>"$FAKE/posts"
        for a in "$@"; do case "$a" in body=@*) cat "${a#body=@}" >"$FAKE/body" ;; esac; done ;;
      */statuses/*) [ ! -f "$FAKE/status-fail" ] || exit 1; echo "status $*" >>"$FAKE/posts" ;;
      *) echo "fake gh: $*" >&2; exit 2 ;;
    esac ;;
  *) echo "fake gh: $*" >&2; exit 2 ;;
esac
EOS
chmod +x "$T/bin/gh"
echo '{"repos": {"acme/app": {"bases": ["beta", "main"]}}}' >"$T/policy.json"
SHA=0123456789abcdef0123456789abcdef01234567
printf 'ran the API: 200\n@notes "quoted" $(x)\n' >"$T/notes"

fresh() { export FAKE="$T/$1"; mkdir -p "$FAKE"
  jq -n --arg h "$SHA" '{state:"OPEN", isCrossRepository:false, baseRefName:"main", headRefOid:$h}' | jq "${2:-.}" >"$FAKE/pr.json"; }
rv() { PATH="$T/bin:$PATH" AUTOMERGE_POLICY="$T/policy.json" bash "$RV" "$@" >"$FAKE/out" 2>&1; RC=$?; }
good() { rv 7 -R acme/app --sha $SHA "$1" --notes "$T/notes"; }
nothing_posted() { [ $RC != 0 ] && [ ! -f "$FAKE/posts" ]; }

fresh pass; good pass
[ $RC = 0 ] && [ "$(head -1 "$FAKE/posts")" = comment ] && grep -q "repos/acme/app/statuses/$SHA .*state=success.*context=routine/release" "$FAKE/posts" \
  && ok "pass: comment first, then routine/release success on the sha" || bad "pass: $RC $(cat "$FAKE/out" "$FAKE/posts" 2>&1)"
[ "$(head -1 "$FAKE/body")" = "Release review: APPROVE $SHA" ] && grep -qF '@notes "quoted" $(x)' "$FAKE/body" && ok "pass: the comment opens with APPROVE <sha> and carries the notes as written" || bad "body: $(cat "$FAKE/body")"
[ "$(wc -l <"$FAKE/out" | tr -d ' ')" = 1 ] && ok "prints one line" || bad "out: $(cat "$FAKE/out")"
fresh rej; good fail
[ $RC = 0 ] && [ "$(head -1 "$FAKE/body")" = "Release review: REJECT $SHA" ] && grep -q "state=failure" "$FAKE/posts" && ok "fail: REJECT comment and a failure status" || bad "rej: $RC $(cat "$FAKE/out")"
fresh empty; printf ' \n\n' >"$T/blank"; rv 7 -R acme/app --sha $SHA pass --notes "$T/blank"
nothing_posted && ok "blank notes refused" || bad "blank: $RC $(cat "$FAKE/out")"
fresh nofile; rv 7 -R acme/app --sha $SHA pass --notes "$T/none"
nothing_posted && ok "missing notes file refused" || bad "nofile: $RC"
fresh short; rv 7 -R acme/app --sha 0123456 pass --notes "$T/notes"
nothing_posted && ok "a short sha is refused" || bad "short: $RC"
fresh word; good maybe
nothing_posted && ok "a verdict other than pass or fail is refused" || bad "word: $RC"
fresh moved '.headRefOid = "ffffffffffffffffffffffffffffffffffffffff"'; good pass
nothing_posted && grep -q "head" "$FAKE/out" && ok "head moved: refused" || bad "moved: $RC $(cat "$FAKE/out")"
fresh closed '.state = "MERGED"'; good pass
nothing_posted && ok "a PR that is not open is refused" || bad "closed: $RC"
fresh work '.baseRefName = "beta"'; good pass
nothing_posted && ok "a PR into the integration branch is not a promotion: refused" || bad "work: $RC"
fresh fork '.isCrossRepository = true'; good pass
nothing_posted && ok "a fork's PR is refused" || bad "fork: $RC"
fresh noread; rm "$FAKE/pr.json"; good pass
nothing_posted && ok "unreadable PR: non-zero, nothing posted" || bad "noread: $RC"
fresh cfail; : >"$FAKE/comment-fail"; good pass
[ $RC != 0 ] && [ ! -f "$FAKE/posts" ] && ok "comment fails: non-zero, no status" || bad "cfail: $RC"
fresh sfail; : >"$FAKE/status-fail"; good pass
[ $RC != 0 ] && ok "status fails: non-zero" || bad "sfail: $RC"
fresh fsfail; : >"$FAKE/status-fail"; good fail
[ $RC != 0 ] && [ ! -f "$FAKE/posts" ] && ok "fail: the failure status goes first; if it fails no REJECT comment is left behind" || bad "fsfail: $RC"

[ "$fails" = 0 ] && echo "all ok" || { echo "$fails failed"; exit 1; }
