#!/bin/bash
# Runs routines/bin/routine-autodeploy against two local bare repos standing in for GitHub, with a stub
# setup-claude-routines committed in one of them and a fake claude-notify. No network, no tokens, no root.
# Covers: the HEAD-moved check, --dry-run, success records the shas, failure records nothing and notifies once,
# and the overlay's routines/skills/ reaching the skills-routines folder (T-102).
# Usage: bash routines/tests/test-routine-autodeploy.sh
set -uo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
AD="$HERE/../bin/routine-autodeploy"
T=$(mktemp -d); trap 'rm -r -- "$T"' EXIT
fails=0
ok()  { echo "ok   $1"; }
bad() { echo "FAIL $1"; fails=$((fails+1)); }
export GIT_AUTHOR_NAME=t GIT_AUTHOR_EMAIL=t@example.invalid GIT_COMMITTER_NAME=t GIT_COMMITTER_EMAIL=t@example.invalid

mkdir -p "$T/bin"
cat >"$T/bin/claude-notify" <<'EOS'
#!/bin/bash
printf '%s\n' "$1" >>"$FAKE_NOTIFY"; echo sent
EOS
chmod +x "$T/bin/claude-notify"
export FAKE_NOTIFY="$T/notify"

# A "remote" repo with a main branch; push <file> <content> adds a commit to it through a work clone.
mkremote() {
  git init -q --bare -b main "$T/$1.git"; git clone -q "$T/$1.git" "$T/$1.work" 2>/dev/null
  echo seed >"$T/$1.work/seed"; git -C "$T/$1.work" add seed; git -C "$T/$1.work" commit -qm seed; git -C "$T/$1.work" push -q origin HEAD:main
}
push() { mkdir -p "$(dirname "$T/$1.work/$2")"; echo "$3" >"$T/$1.work/$2"; git -C "$T/$1.work" add "$2"; git -C "$T/$1.work" commit -qm "$2"; git -C "$T/$1.work" push -q origin HEAD:main; }
# The stub installer logs its overlay and exits $STUB_RC (a file in the checkout decides: "fail" makes it fail).
stub='#!/bin/bash
echo "installer overlay=$AGENT_OVERLAY_DIR host=$AGENT_RULES_HOST" >>"$DEPLOY_LOG"
[ ! -e "$(dirname "$0")/fail" ] || { echo "== check"; echo "routine x: bad SCHEDULE" >&2; exit 1; }'
mkremote setup; mkremote scripts
push scripts ai-tools/agent-overlay/routines/skills/sup/SKILL.md v1
mkdir -p "$T/skills-dest/gone"; echo old >"$T/skills-dest/gone/SKILL.md"   # a skill deleted upstream, still on the VPS
printf '%s\n' "$stub" >"$T/setup.work/setup-claude-routines"; chmod +x "$T/setup.work/setup-claude-routines"
git -C "$T/setup.work" add setup-claude-routines; git -C "$T/setup.work" commit -qm stub; git -C "$T/setup.work" push -q origin HEAD:main

export AUTODEPLOY_DIR="$T/state" AUTODEPLOY_SETUP_URL="$T/setup.git" AUTODEPLOY_SCRIPTS_URL="$T/scripts.git" \
       AUTODEPLOY_CRED_USER= AUTODEPLOY_NOTIFY="$T/bin/claude-notify" DEPLOY_LOG="$T/deploy.log" \
       AUTODEPLOY_SKILLS_DEST="$T/skills-dest" AUTODEPLOY_SKILLS_OWNER=
run() { bash "$AD" "$@" >"$T/out" 2>&1; RC=$?; }
installs() { grep -c installer "$DEPLOY_LOG" 2>/dev/null || echo 0; }
sha() { git -C "$T/$1.work" rev-parse HEAD; }

# 1. dry-run on a fresh VPS: says it would deploy, installs nothing, records nothing, clones nothing.
run --dry-run
[ "$RC" = 0 ] && grep -q 'would deploy' "$T/out" && [ "$(installs)" = 0 ] && [ ! -e "$T/state/last" ] && [ ! -d "$T/state/scripts" ] \
  && ok "dry-run lists the deploy and changes nothing" || { bad "dry-run (rc=$RC)"; cat "$T/out"; }

# 2. first real run deploys both heads, from the clone of the overlay, in local mode, and logs one line.
run
[ "$RC" = 0 ] && [ "$(installs)" = 1 ] && grep -q "overlay=$T/state/scripts/ai-tools/agent-overlay host=local" "$DEPLOY_LOG" \
  && [ "$(cat "$T/state/last")" = "$(sha setup) $(sha scripts)" ] && grep -q "^deployed $(sha setup | cut -c1-8) $(sha scripts | cut -c1-8)\$" "$T/out" \
  && ok "first run deploys and records both shas" || { bad "first run (rc=$RC)"; cat "$T/out"; }

# 2b. the overlay's routine skills are copied, and a skill gone upstream is removed (T-102: scripts#109 deployed its timer
#     but the VPS kept the old supervisor scan.py until a laptop sync-agent-rules).
[ "$(cat "$T/skills-dest/sup/SKILL.md" 2>/dev/null)" = v1 ] && [ ! -e "$T/skills-dest/gone" ] \
  && ok "first run syncs routine skills" || { bad "skills sync"; ls -R "$T/skills-dest"; }

# 3. HEAD-moved check: nothing moved -> no install, no output on the timer path.
run
[ "$RC" = 0 ] && [ "$(installs)" = 1 ] && ! grep -q deployed "$T/out" && ok "heads unmoved: no second install" || { bad "unmoved (rc=$RC)"; cat "$T/out"; }

# 4. only the overlay moved -> deploys again; dry-run now reports it and still records nothing.
push scripts routine.conf one
run --dry-run
[ "$(cat "$T/state/last")" != "$(sha setup) $(sha scripts)" ] && grep -q 'would deploy' "$T/out" && [ "$(installs)" = 1 ] && ok "dry-run sees a moved overlay head" || { bad "dry-run after move"; cat "$T/out"; }
run
[ "$RC" = 0 ] && [ "$(installs)" = 2 ] && [ "$(cat "$T/state/last")" = "$(sha setup) $(sha scripts)" ] && ok "moved overlay head deploys" || { bad "overlay move (rc=$RC)"; cat "$T/out"; }
push scripts ai-tools/agent-overlay/routines/skills/sup/SKILL.md v2
run
[ "$RC" = 0 ] && [ "$(cat "$T/skills-dest/sup/SKILL.md")" = v2 ] && ok "a skill-only merge reaches the VPS" || { bad "skill-only merge (rc=$RC)"; cat "$T/out"; }

# 5. only this repo moved, and the install breaks -> state keeps the old shas, exit 1, exactly one notify line across two ticks.
good=$(cat "$T/state/last")
push setup fail 1
run; rc1=$RC; run; rc2=$RC
[ "$rc1" = 1 ] && [ "$rc2" = 1 ] && [ "$(cat "$T/state/last")" = "$good" ] && [ "$(grep -c . "$T/notify")" = 1 ] && grep -q 'FAILED' "$T/notify" \
  && ok "failed install: old shas kept, retried, one Telegram line" || { bad "failure path ($rc1/$rc2)"; cat "$T/out" "$T/notify"; }

# 6. the fix merges -> next tick deploys it and clears the failure memory.
git -C "$T/setup.work" rm -q fail; git -C "$T/setup.work" commit -qm fix; git -C "$T/setup.work" push -q origin HEAD:main
run
[ "$RC" = 0 ] && [ "$(cat "$T/state/last")" = "$(sha setup) $(sha scripts)" ] && [ ! -e "$T/state/notified" ] && ok "fix deploys and clears the failure" || { bad "recovery (rc=$RC)"; cat "$T/out"; }

[ "$fails" = 0 ] && echo "all routine-autodeploy tests passed" || { echo "$fails failed"; exit 1; }
