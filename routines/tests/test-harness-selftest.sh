#!/bin/bash
# Run: bash routines/tests/test-harness-selftest.sh   (no network, no tokens). Exit 0 = all cases pass.
# Red and green fixtures for harness-selftest checks 1-5; every path is injected.
S="$(cd "$(dirname "$0")/.." && pwd)/bin/harness-selftest"
G="$(cd "$(dirname "$0")/../.." && pwd)/claude-remote-hooks"
T=$(mktemp -d); trap 'rm -rf "$T"' EXIT
fail=0
new() { # new <name>: a green fixture home
  d="$T/$1"; mkdir -p "$d/skills/ship" "$d/skills/other"
  echo '{"hooks":{}}' >"$d/settings.json"; echo "# ship" >"$d/skills/ship/SKILL.md"; echo "# o" >"$d/skills/other/SKILL.md"
  ln -s "$d/skills/other" "$d/skills/link-ok"
}
printf '#!/bin/bash\nREMOTE_SKILLS="ship other"\n' >"$T/sync"
chk() { # chk <expect: pass|fail> <label> <args...>
  e=$1; l=$2; shift 2
  out=$("$S" "$@" 2>&1); rc=$?
  case $e in pass) [ $rc -eq 0 ] ;; fail) [ $rc -eq 1 ] && grep -q '^FAIL' <<<"$out" ;; esac \
    && echo "ok   $e  $l" || { echo "FAIL $e  $l (rc=$rc)"; echo "$out" | sed 's/^/     /'; fail=1; }
}
new green
chk pass "green fixture, checks 1-3" --only 1,2,3 --claude-dir "$T/green" --sync-script "$T/sync"
# check 1
new badjson; echo '{"hooks": ' >"$T/badjson/settings.json"
chk fail "invalid settings.json" --only 1 --claude-dir "$T/badjson"
new badlocal; echo '{oops}' >"$T/badlocal/settings.local.json"
chk fail "invalid settings.local.json" --only 1 --claude-dir "$T/badlocal"
new nosettings; rm "$T/nosettings/settings.json"
chk fail "missing settings.json" --only 1 --claude-dir "$T/nosettings"
echo '{"a":1,}' >"$T/extra.json"
chk fail "invalid --settings file" --only 1 --claude-dir "$T/green" --settings "$T/extra.json"
echo '{"a":1}' >"$T/extra-ok.json"
chk pass "valid --settings file" --only 1 --claude-dir "$T/green" --settings "$T/extra-ok.json"
# check 2
new noskill; rm -r "$T/noskill/skills/other"
chk fail "REMOTE_SKILLS names a removed skill" --only 2 --claude-dir "$T/noskill" --sync-script "$T/sync"
new nomd; rm "$T/nomd/skills/other/SKILL.md"
chk fail "skill dir without SKILL.md" --only 2 --claude-dir "$T/nomd" --sync-script "$T/sync"
chk fail "sync script missing" --only 2 --claude-dir "$T/green" --sync-script "$T/nope"
printf '#!/bin/bash\necho hi\n' >"$T/sync-nolist"
chk fail "no REMOTE_SKILLS line" --only 2 --claude-dir "$T/green" --sync-script "$T/sync-nolist"
# check 3
new dangling; ln -s "$T/gone" "$T/dangling/skills/broken"
chk fail "dangling skill symlink" --only 3 --claude-dir "$T/dangling"
# check 4: the real guard is green; a copy without the promotion allowance is red
chk pass "real guard allows a promotion merge" --only 4 --guard-dir "$G"
cp -r "$G" "$T/guard-red"; sed -i.bak 's/^PROMOTION_HEAD = .*/PROMOTION_HEAD = "nothing\/"/' "$T/guard-red/token_guard/merge.py"
chk fail "guard without chore/promote- allowance" --only 4 --guard-dir "$T/guard-red"
cp -r "$G" "$T/guard-red2"; sed -i.bak 's/^\(PROMOTION_HEAD = "chore\/promote-"\)/\1\nPROMOTION_HEAD = "zzz-"/' "$T/guard-red2/token_guard/merge.py"
chk fail "guard that refuses the sample promotion merge (runtime check)" --only 4 --guard-dir "$T/guard-red2"
# check 5: a fake ssh runs the remote command against a fixture home standing in for claude-agent's
mkdir -p "$T/bin" "$T/vps/.claude"
printf '#!/bin/bash\nc=${!#}; HOME="%s" bash -c "${c#sudo -n -u claude-agent }"\n' "$T/vps" >"$T/bin/ssh"; chmod +x "$T/bin/ssh"
vps() { echo "$1" >"$T/vps/.claude/settings.json"; PATH="$T/bin:$PATH" chk "$2" "$3" --only 5 --remote; }
vps '{"permissions":{"defaultMode":"bypassPermissions","disableAutoMode":"disable"}}' pass "VPS stays in bypass: auto mode disabled"
vps '{"permissions":{"defaultMode":"bypassPermissions"}}' fail "app can switch a VPS session to auto (T-61)"
vps '{"permissions":{"defaultMode":"auto","disableAutoMode":"disable"}}' fail "VPS default mode is not bypass"
vps '{"permissions": ' fail "VPS settings.json invalid"
# check 5 covers every account home (main, alt, alt2), not only ~/.claude
ok='{"permissions":{"defaultMode":"bypassPermissions","disableAutoMode":"disable"}}'
echo "$ok" >"$T/vps/.claude/settings.json"; mkdir -p "$T/vps/.claude-alt"
echo '{"permissions":{"defaultMode":"bypassPermissions"}}' >"$T/vps/.claude-alt/settings.json"
PATH="$T/bin:$PATH" chk fail "alt account lets the app switch to auto" --only 5 --remote
echo "$ok" >"$T/vps/.claude-alt/settings.json"
PATH="$T/bin:$PATH" chk pass "main and alt both bypass, auto disabled" --only 5 --remote
# check 6: no session recorded auto mode after the settings that disable it were written
mkdir -p "$T/vps/.claude/projects/p"; ln -s ../.claude/projects "$T/vps/.claude-alt/projects"
touch -d '2026-12-08 05:00Z' "$T/vps/.claude/settings.json" "$T/vps/.claude-alt/settings.json"
tr6() { printf '{"timestamp":"%s","permissionMode":"%s"}\n' "$2" "$3" >>"$T/vps/.claude/projects/p/$1.jsonl"; }
tr6 old 2026-12-07T16:00:00Z auto; tr6 new 2026-12-08T06:00:00Z bypassPermissions
PATH="$T/bin:$PATH" chk pass "auto only before the settings took effect" --only 6 --remote
tr6 old 2026-12-08T06:52:00Z auto
PATH="$T/bin:$PATH" chk fail "a session recorded auto after the sync (pre-sync process still live)" --only 6 --remote
tr6 old 2026-12-08T07:30:00Z bypassPermissions
PATH="$T/bin:$PATH" chk pass "that session resumed in bypass after a restart" --only 6 --remote
# check 7: VPS hooks match origin/main of the guard repo (HS_HOST=localhost runs the remote side here)
git init -q -b main "$T/up7"; mkdir -p "$T/up7/claude-remote-hooks/token_guard" "$T/hooks7/token_guard"
echo a >"$T/up7/claude-remote-hooks/token-guard.py"; echo b >"$T/up7/claude-remote-hooks/token_guard/rm.py"
git -C "$T/up7" add -A; git -C "$T/up7" -c user.email=t@t -c user.name=t commit -qm a; git clone -q "$T/up7" "$T/c7"
cp "$T/up7/claude-remote-hooks/token-guard.py" "$T/hooks7/"
HS_HOST=localhost HS_HOOKS_DIR="$T/hooks7" chk fail "VPS lacks token_guard/rm.py from origin/main" --only 7 --guard-dir "$T/c7/claude-remote-hooks"
cp "$T/up7/claude-remote-hooks/token_guard/rm.py" "$T/hooks7/token_guard/"
HS_HOST=localhost HS_HOOKS_DIR="$T/hooks7" chk pass "VPS hooks match origin/main" --only 7 --guard-dir "$T/c7/claude-remote-hooks"
echo c >"$T/up7/claude-remote-hooks/token_guard/rm.py"; git -C "$T/up7" -c user.email=t@t -c user.name=t commit -qam b
HS_HOST=localhost HS_HOOKS_DIR="$T/hooks7" chk fail "origin/main moved on, VPS (and the clone) did not" --only 7 --guard-dir "$T/c7/claude-remote-hooks"
# T-39: installed copy (/usr/local/bin) is not inside a checkout, so the guard repo must be found without --guard-dir
git -C "$T/c7" pull -q; cp "$T/c7/claude-remote-hooks/token_guard/rm.py" "$T/hooks7/token_guard/"
mkdir -p "$T/inst/bin" "$T/home/Projects"; cp "$S" "$T/inst/bin/harness-selftest"; ln -s "$T/c7" "$T/home/Projects/claude-agent-setup"
S0=$S; S="$T/inst/bin/harness-selftest"
HOME="$T/home" HS_AUTODEPLOY_DIR="$T/none" HS_HOST=localhost HS_HOOKS_DIR="$T/hooks7" chk pass "installed copy finds the checkout under ~/Projects" --only 7
rm "$T/home/Projects/claude-agent-setup"
HOME="$T/home" HS_AUTODEPLOY_DIR="$T/none" HS_HOST=localhost HS_HOOKS_DIR="$T/hooks7" chk fail "no checkout anywhere: FAIL names what it tried" --only 7
S=$S0
# 2026-12-09: check 4 read the guard dir before check 7 resolved it, so --only 4 with no flag always failed
HS_GUARD_DIR= chk pass "check 4 finds the guard without --guard-dir" --only 4
# check 8 (T-111): every build conf (has BASE=) names PROD_BRANCH and PROMOTE=auto|tap
mkdir -p "$T/c8ok" "$T/c8nokey" "$T/c8badpromote" "$T/c8nobase"
printf 'BASE=beta\nPROD_BRANCH=main\nPROMOTE=auto\n' >"$T/c8ok/a.conf"
printf 'BASE=beta\nPROMOTE=auto\n' >"$T/c8nokey/a.conf"
printf 'BASE=beta\nPROD_BRANCH=main\nPROMOTE=maybe\n' >"$T/c8badpromote/a.conf"
printf 'REPO=x\n' >"$T/c8nobase/a.conf"
chk pass "conf with PROD_BRANCH and PROMOTE=auto" --only 8 --conf-dir "$T/c8ok"
chk fail "conf without PROD_BRANCH" --only 8 --conf-dir "$T/c8nokey"
chk fail "conf with PROMOTE not auto|tap" --only 8 --conf-dir "$T/c8badpromote"
chk pass "conf with no BASE is not a build routine" --only 8 --conf-dir "$T/c8nobase"
chk fail "conf dir missing" --only 8 --conf-dir "$T/c8nodir"
exit $fail
