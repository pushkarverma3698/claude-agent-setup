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
exit $fail
