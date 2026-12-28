#!/bin/bash
# Runs routines/bin/release-review-plan against a local git origin and a fake gh/tracker. No network.
set -uo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
RP="$HERE/../bin/release-review-plan"
T=$(mktemp -d); trap 'rm -r -- "$T"' EXIT
fails=0; ok() { echo "ok   $1"; }; bad() { echo "FAIL $1"; fails=$((fails+1)); }
mkdir -p "$T/bin"
cat >"$T/bin/gh" <<'EOS'
#!/bin/bash
echo "gh $*" >>"$FAKE/calls"
case "$1 $2" in
  "pr list") cat "$FAKE/open.json" 2>/dev/null || exit 1 ;;
  "api repos/acme/app/commits/"*) cat "$FAKE/statuses.json" 2>/dev/null || echo '[]' ;;
  "pr create") : ;;
  *) exit 2 ;;
esac
EOS
printf '#!/bin/bash\necho "tracker $*" >>"$FAKE/calls"\n' >"$T/bin/tracker"; chmod +x "$T/bin/gh" "$T/bin/tracker"
export GIT_AUTHOR_NAME=t GIT_AUTHOR_EMAIL=t@x GIT_COMMITTER_NAME=t GIT_COMMITTER_EMAIL=t@x
export RELEASE_REVIEW_STATE="$T/state"

# origin: main, and beta = main + four squash-merged PRs
git init -q --bare "$T/origin.git"; git init -q -b main "$T/w"; cd "$T/w" || exit 1
echo 0 >f; git add f; git commit -qm base; git remote add origin "$T/origin.git"; git push -q origin main; git push -q origin main:beta
git checkout -q beta 2>/dev/null || git checkout -q -b beta
for i in 5 6 7 8; do echo "$i" >"f$i"; git add "f$i"; git commit -qm "T-$i: change $i (#$i)"; done
git push -q origin beta
rp() { PATH="$T/bin:$PATH" FAKE="$T" bash "$RP" "$@" 2>&1; }
git clone -q "$T/origin.git" "$T/c"
C=(-R acme/app --dir "$T/c")

out=$(rp batches "${C[@]}"); [ "$out" = "5 6 7 8" ] && ok "four PRs: one batch" || bad "batch4: $out"
cd "$T/w"; for i in 9 10 11 12 13; do echo "$i" >"f$i"; git add "f$i"; git commit -qm "T-$i: change $i (#$i)"; done; git push -q origin beta
out=$(rp batches "${C[@]}"); [ "$(wc -l <<<"$out" | tr -d ' ')" = 2 ] && [ "$(head -1 <<<"$out")" = "5 6 7 8 9 10 11 12" ] && ok "nine PRs: batches of at most 8" || bad "batch9: $out"
printf '5\n6\n7\n8\n9\n10\n11\n12\n' >"$T/reviewed"; out=$(rp batches "${C[@]}" --reviewed "$T/reviewed"); [ "$out" = 13 ] && ok "a PR merged after the read is a new batch" || bad "reviewed: $out"

rp precheck "${C[@]}" >/dev/null; [ $? = 0 ] && ok "PRs ahead: precheck lets the run start" || bad "precheck ahead"
echo '[]' >"$T/open.json"; rp precheck "${C[@]}" >/dev/null; [ $? = 0 ] && ok "no promotion PR: run" || bad "precheck nopr"
head=$(git -C "$T/w" rev-parse HEAD)
echo "[{\"headRefName\":\"chore/promote-x\",\"headRefOid\":\"$head\"}]" >"$T/open.json"
echo '[{"id":1,"context":"routine/release","state":"success","created_at":"2026-12-28T00:00:00Z"}]' >"$T/statuses.json"
rp precheck "${C[@]}" >/dev/null; [ $? = 1 ] && ok "promotion head passed and holds beta: 0 tokens" || bad "precheck passed"
echo '[{"id":1,"context":"routine/release","state":"failure","created_at":"2026-12-28T00:00:00Z"}]' >"$T/statuses.json"
rp precheck "${C[@]}" >/dev/null; [ $? = 0 ] && ok "rejected head: run" || bad "precheck rejected"
echo '[{"id":1,"context":"routine/release","state":"success","created_at":"2026-12-28T00:00:00Z"}]' >"$T/statuses.json"
echo "[{\"headRefName\":\"chore/promote-x\",\"headRefOid\":\"$(git -C "$T/w" rev-parse HEAD~1)\"}]" >"$T/open.json"
rp precheck "${C[@]}" >/dev/null; [ $? = 0 ] && ok "passed head missing a newer PR: run" || bad "precheck stale"
rm -f "$T/open.json"; rp precheck "${C[@]}" >/dev/null; [ $? = 0 ] && ok "gh unreadable: run as usual" || bad "precheck gh"

# one bad PR in the batch: #6 is reverted on its own branch, its card reopened, the others untouched
rm -f "$T/calls"; out=$(rp revert 6 "${C[@]}" --project agent-setup); rc=$?
git -C "$T/origin.git" log --format=%s chore/release-revert-6 | head -1 | grep -q '^Revert "T-6: change 6 (#6)"' \
  && [ ! -e "$T/c/f6" ] && [ -e "$T/c/f5" ] && [ -e "$T/c/f7" ] \
  && grep -q "tracker reopen T-6 .*--project agent-setup" "$T/calls" && ! grep -q "reopen T-[578]" "$T/calls" \
  && grep -q "pr create .*--base beta" "$T/calls" && [ $rc = 0 ] && ok "one bad PR: reverted alone on beta, its card reopened, the rest kept" || bad "revert: $rc $out"
rm -f "$T/calls"; out=$(rp revert 99 "${C[@]}" --project agent-setup); [ $? != 0 ] && [ ! -e "$T/calls" ] && ok "a PR not ahead of main is refused" || bad "revert99: $out"
# a conflict pushes nothing
cd "$T/w"; echo changed >f7; git add f7; git commit -qm "T-20: touch f7 (#20)"; git push -q origin beta
rm -f "$T/calls"; out=$(rp revert 7 "${C[@]}" --project agent-setup); rc=$?
[ $rc = 3 ] && ! git -C "$T/origin.git" rev-parse -q --verify chore/release-revert-7 >/dev/null && [ ! -e "$T/calls" ] && ok "a conflicting revert: exit 3, nothing pushed, no card change" || bad "conflict: $rc $out"

# lessons: one a day per project, with a proving PR
rp lesson agent-setup >/dev/null; [ $? != 0 ] && ok "no proving PR: no lesson" || bad "lesson noproof"
rp lesson agent-setup acme/app#6 >/dev/null; [ $? = 0 ] && ok "first lesson of the day allowed" || bad "lesson first"
rp lesson agent-setup acme/app#8 >/dev/null; [ $? != 0 ] && ok "second lesson the same day refused" || bad "lesson second"
rp lesson oplify acme/app#8 >/dev/null; [ $? = 0 ] && ok "another project has its own lesson" || bad "lesson other"

[ "$fails" = 0 ] && echo "all ok" || { echo "$fails failed"; exit 1; }
