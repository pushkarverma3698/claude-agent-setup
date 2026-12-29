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
k=none; [ "${1:-}" = --kind ] && { k=$2; shift 2; }
echo "$k" >>"$FAKE_NOTIFY.kinds"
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
push scripts ai-tools/agent-overlay/skills/ship/SKILL.md ship1
for f in claude-remote-hooks/token-guard.py claude-remote-hooks/token_guard/merge.py claude-remote-hooks/verdict-stop.py \
         claude-remote-hooks/wip-save.py claude-remote-hooks/guard-bash.sh claude-remote-hooks/agy-guard claude-remote-hooks/agy-guard.json claude-remote-hooks/brief-update session-brief skills/work-the-tracker/SKILL.md; do
  mkdir -p "$(dirname "$T/setup.work/$f")"; echo "$f v1" >"$T/setup.work/$f"
done
git -C "$T/setup.work" add -A; git -C "$T/setup.work" commit -qm hooks
mkdir -p "$T/hooks-dest/token_guard" "$T/gskills/caveman"; echo old >"$T/hooks-dest/token_guard/gone.py"; echo keep >"$T/gskills/caveman/SKILL.md"
mkdir -p "$T/skills-remote"; ln -s ../skills-dest/gone "$T/skills-remote/gone"; ln -s ../gskills/caveman "$T/skills-remote/caveman"
mkdir -p "$T/skills-dest/gone"; echo old >"$T/skills-dest/gone/SKILL.md"   # a skill deleted upstream, still on the VPS
printf '%s\n' "$stub" >"$T/setup.work/setup-claude-routines"; chmod +x "$T/setup.work/setup-claude-routines"
git -C "$T/setup.work" add setup-claude-routines; git -C "$T/setup.work" commit -qm stub; git -C "$T/setup.work" push -q origin HEAD:main

export AUTODEPLOY_DIR="$T/state" AUTODEPLOY_SETUP_URL="$T/setup.git" AUTODEPLOY_SCRIPTS_URL="$T/scripts.git" \
       AUTODEPLOY_CRED_USER= AUTODEPLOY_NOTIFY="$T/bin/claude-notify" DEPLOY_LOG="$T/deploy.log" \
       AUTODEPLOY_SKILLS_DEST="$T/skills-dest" AUTODEPLOY_SKILLS_OWNER= \
       AUTODEPLOY_HOOKS_DEST="$T/hooks-dest" AUTODEPLOY_GLOBAL_SKILLS_DEST="$T/gskills" \
       AUTODEPLOY_ROUTINES_ENV="$T/routines.env" AUTODEPLOY_RUNUSER="$T/bin/runuser" AUTODEPLOY_HOME_ROOT="$T/home"
echo 'CLAUDE_PROFILES="main alt agy-1:agy"' >"$T/routines.env"
printf '#!/bin/sh\necho "$2" >>"%s/runuser.log"; shift 3; exec "$@"\n' "$T" >"$T/bin/runuser"; chmod +x "$T/bin/runuser"
mkdir -p "$T/home/agy-1/.gemini/config"; echo '{"other": 1}' >"$T/home/agy-1/.gemini/config/hooks.json"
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

# 2b2. T-382: each routine skill is linked where Claude lists skills, a dead link goes, a link to a global skill stays.
[ "$(cat "$T/skills-remote/sup/SKILL.md" 2>/dev/null)" = v1 ] && [ "$(readlink "$T/skills-remote/sup")" = ../skills-dest/sup ] \
  && [ ! -L "$T/skills-remote/gone" ] && [ "$(readlink "$T/skills-remote/caveman")" = ../gskills/caveman ] \
  && ok "first run links routine skills into the skill list" || { bad "skill links"; ls -la "$T/skills-remote"; }

# 2c. T-154: the hooks and the global skills land too; a module gone upstream goes, a skill from elsewhere stays.
[ "$(cat "$T/hooks-dest/token-guard.py" 2>/dev/null)" = "claude-remote-hooks/token-guard.py v1" ] \
  && [ "$(cat "$T/hooks-dest/token_guard/merge.py" 2>/dev/null)" = "claude-remote-hooks/token_guard/merge.py v1" ] \
  && [ ! -e "$T/hooks-dest/token_guard/gone.py" ] && [ -x "$T/hooks-dest/verdict-stop.py" ] && [ -f "$T/hooks-dest/session-brief" ] && [ -x "$T/hooks-dest/brief-update" ] \
  && ok "first run installs the hooks" || { bad "hooks sync"; ls -lR "$T/hooks-dest"; }
[ "$(cat "$T/gskills/work-the-tracker/SKILL.md" 2>/dev/null)" = "skills/work-the-tracker/SKILL.md v1" ] && [ "$(cat "$T/gskills/ship/SKILL.md" 2>/dev/null)" = ship1 ] \
  && [ "$(cat "$T/gskills/caveman/SKILL.md")" = keep ] && ok "first run installs global skills from both repos, others kept" || { bad "global skills"; ls -R "$T/gskills"; }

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

# 2d. T-256: each agy account gets the guard hook (merged into what is there), no other account does.
python3 -I -c 'import json,sys; d=json.load(open(sys.argv[1])); assert d["other"]==1 and d["agy-guard"]["PreToolUse"][0]["hooks"][0]["command"]==sys.argv[2]' \
    "$T/home/agy-1/.gemini/config/hooks.json" "$T/hooks-dest/agy-guard" && [ -x "$T/hooks-dest/agy-guard" ] \
    && [ -f "$T/hooks-dest/agy-guard.json" ] && [ "$(sort -u "$T/runuser.log")" = agy-1 ] \
  && ok "agy accounts get the agy-guard hook" || { bad "agy hook"; cat "$T/out" "$T/runuser.log"; }

# 5. only this repo moved, and the install breaks -> state keeps the old shas, exit 1, exactly one notify line across two ticks.
good=$(cat "$T/state/last")
push setup fail 1
run; rc1=$RC; run; rc2=$RC
[ "$rc1" = 1 ] && [ "$rc2" = 1 ] && [ "$(cat "$T/state/last")" = "$good" ] && [ "$(grep -c . "$T/notify")" = 1 ] && grep -q 'FAILED' "$T/notify" \
  && [ "$(cat "$T/notify.kinds" 2>/dev/null)" = alert ] \
  && ok "failed install: old shas kept, retried, one alert Telegram line" || { bad "failure path ($rc1/$rc2)"; cat "$T/out" "$T/notify" "$T/notify.kinds" 2>/dev/null; }

# 6. the fix merges -> next tick deploys it and clears the failure memory.
git -C "$T/setup.work" rm -q fail; git -C "$T/setup.work" commit -qm fix; git -C "$T/setup.work" push -q origin HEAD:main
run
[ "$RC" = 0 ] && [ "$(cat "$T/state/last")" = "$(sha setup) $(sha scripts)" ] && [ ! -e "$T/state/notified" ] && ok "fix deploys and clears the failure" || { bad "recovery (rc=$RC)"; cat "$T/out"; }

# 7. T-154: a deploy that installs a new routine-autodeploy ran the old one; the new script deploys once more, then rests.
cp "$AD" "$T/ad-new"; echo "# new version" >>"$T/ad-new"; n0=$(installs)
bash "$T/ad-new" >"$T/out" 2>&1; r1=$?; bash "$T/ad-new" >"$T/out2" 2>&1; r2=$?
[ "$r1" = 0 ] && [ "$r2" = 0 ] && [ "$(installs)" = $((n0+1)) ] && grep -q '^deployed' "$T/out" && ! grep -q deployed "$T/out2" \
  && ok "a changed autodeploy script redeploys once" || { bad "self-update ($r1/$r2)"; cat "$T/out" "$T/out2"; }

[ "$fails" = 0 ] && echo "all routine-autodeploy tests passed" || { echo "$fails failed"; exit 1; }
