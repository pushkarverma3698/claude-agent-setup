#!/bin/bash
# Runs setup-claude-routines against a fake ssh, systemctl and install, with every absolute install path remapped into a
# temp root, and checks that the seven VPS scripts and nine units land byte-identical with the mode and owner the VPS has
# (2026-11-02: they lived only on the VPS, so nobody could review or reinstall them). No network, no root.
# Usage: bash routines/tests/test-vps-scripts.sh
set -uo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="$HERE/../.."
T=$(mktemp -d); trap 'rm -r -- "$T"' EXIT
fails=0
ok()  { echo "ok   $1"; }
bad() { echo "FAIL $1"; fails=$((fails+1)); }
R="$T/root"; mkdir -p "$T/bin" "$T/defs" "$R" "$R/var/lib/systemd/timers" "$R/etc/needrestart/conf.d"
printf '#!/bin/sh\n[ "$1" = -cqf ] && grep -q NOPASSWD "$2"\n' >"$T/bin/visudo"; chmod +x "$T/bin/visudo"   # syntax check stand-in
: >"$T/calls.log"
printf 'PROFILE=main\nREPO=acme\nSCHEDULE="03:04"\n' >"$T/defs/demo.conf"; echo demo >"$T/defs/demo.md"

# ssh <host> <cmd>: runs locally. The root script on stdin gets its absolute paths remapped into $R.
cat >"$T/bin/ssh" <<'EOS'
#!/bin/bash
shift; cmd="$*"
case "$cmd" in
  "mktemp -d") mktemp -d ;;
  "tar -xf - -C "*) bash -c "$cmd" ;;
  "sudo -n env STAGE="*)
    sed -e "s#/usr/local/bin#$ROOT/usr/local/bin#g" -e "s#/usr/local/lib/claude-routines#$ROOT/usr/local/lib/claude-routines#g" -e "s#/etc/systemd/system#$ROOT/etc/systemd/system#g" \
        -e "s#/etc/claude-routines#$ROOT/etc/claude-routines#g" -e "s#/etc/claude-tokens#$ROOT/etc/claude-tokens#g" -e "s#/home/claude-agent#$ROOT/home/claude-agent#g" \
        -e "s#/var/lib/systemd#$ROOT/var/lib/systemd#g" -e "s#/etc/needrestart#$ROOT/etc/needrestart#g" -e "s#/etc/sudoers.d#$ROOT/etc/sudoers.d#g" \
        -e "s#/var/log/telegram#$ROOT/var/log/telegram#g" \
        -e "s#/var/lib/claude-routines#$ROOT/var/lib/claude-routines#g" \
        -e "s#/proc/#$ROOT/proc/#g" \
        -e 's#"${rearm\[@\]}"#${rearm[@]+"${rearm[@]}"}#' |   # bash 3.2 (macOS) trips on an empty array under set -u; the VPS has bash 5
     eval "${cmd#sudo -n }" ;;
  "sudo -n bash -c "*"/etc/claude-routines"*) [ -n "${COPY_DEFS:-}" ] || { cat >/dev/null; exit 0; }
    cmd=${cmd#sudo -n }; bash -c "${cmd//\/etc\/claude-routines/$ROOT/etc/claude-routines}" ;;
  *) cat >/dev/null ;;
esac
EOS
cat >"$T/bin/systemctl" <<'EOS'
#!/bin/bash
echo "systemctl $*" >>"$CALLS"
case "$1" in
  is-active) [ -n "${ACTIVE_UNIT:-}" ] && [ "${!#}" = "$ACTIVE_UNIT" ] && exit 0; exit 1 ;;
  show) echo soon ;;
esac
exit 0
EOS
# GNU `install -D -m MODE [-o O -g G] SRC DEST` in bash (the laptop's BSD install has no -D); the requested owner is logged
cat >"$T/bin/install" <<'EOS'
#!/bin/bash
m=755; while [ $# -gt 2 ]; do case "$1" in -m) m=$2; shift 2;; -o|-g) echo "owner $2" >>"$CALLS"; shift 2;; *) shift;; esac; done
mkdir -p "$(dirname "$2")" && cp "$1" "$2" && chmod "$m" "$2"
EOS
printf '#!/bin/bash\nexit 0\n' >"$T/bin/chown"   # not root; claude-agent does not exist here
printf '#!/bin/bash\necho "usermod $*" >>"$CALLS"\n' >"$T/bin/usermod"; chmod +x "$T/bin/usermod"
chmod +x "$T/bin/"*

printf 'AGENT_RULES_HOST=fake\n' >"$T/env"
run() {
  mkdir -p "$T/home/.claude/hooks"
  # HOME is a temp dir: routine-policy --install writes under ~/.claude/hooks
  HOME="$T/home" PATH="$T/bin:$PATH" ROOT="$R" ROUTINES_ALLOW_UNMERGED=1 CALLS="$T/calls.log" AGENT_SETUP_ENV="$T/env" ROUTINE_CONF_DIR="$T/defs" \
    bash "$REPO/setup-claude-routines" >"$T/out" 2>&1; echo "$?"
}
mode() { stat -c %a "$1" 2>/dev/null || stat -f %Lp "$1"; }

rc=$(run)
[ -z "${VERBOSE:-}" ] || { cat "$T/out" "$T/calls.log"; }
[ "$rc" = 0 ] && ok "setup-claude-routines runs against the fakes" || bad "setup rc=$rc: $(tail -5 "$T/out")"
cp "$T/calls.log" "$T/calls-first.log"

# T-111: a build conf (has BASE) with no PROD_BRANCH or a bad PROMOTE stops the install: non-zero, reason on stderr, nothing installed
for case in "BASE=beta\nPROMOTE=auto\n|PROD_BRANCH is missing" "BASE=beta\nPROD_BRANCH=main\nPROMOTE=maybe\n|PROMOTE must be auto or tap"; do
  mkdir -p "$T/defs-bad"; rm -f "$T/defs-bad/"*; printf "PROFILE=main\nREPO=acme\nSCHEDULE=\"03:04\"\n${case%%|*}" >"$T/defs-bad/demo.conf"; echo demo >"$T/defs-bad/demo.md"
  : >"$T/calls-bad.log"
  HOME="$T/home" PATH="$T/bin:$PATH" ROOT="$R" ROUTINES_ALLOW_UNMERGED=1 CALLS="$T/calls-bad.log" AGENT_SETUP_ENV="$T/env" ROUTINE_CONF_DIR="$T/defs-bad" \
    bash "$REPO/setup-claude-routines" >"$T/out-bad" 2>&1; brc=$?
  [ "$brc" != 0 ] && grep -q "${case#*|}" "$T/out-bad" && ! grep -q 'systemctl' "$T/calls-bad.log" \
    && ok "setup refuses a build conf: ${case#*|}" || bad "setup did not refuse (rc=$brc): $(tail -3 "$T/out-bad")"
done

bins="claude-agent-fetch claude-clutter-clean claude-disk-guard claude-remote-serve claude-remote-update claude-session-reaper claude-wake-on-error routine-worktree"
units="claude-agent-fetch.service claude-agent-fetch.timer claude-clutter-clean.service claude-clutter-clean.timer claude-disk-guard.service claude-disk-guard.timer claude-remote-update.service claude-remote-update.timer claude-remote@.service claude-session-reaper.service claude-session-reaper.timer claude-wip-sweep.service claude-wip-sweep.timer"
for f in $bins; do
  d="$R/usr/local/bin/$f"
  if cmp -s "$REPO/routines/bin/$f" "$d" && [ "$(mode "$d")" = 755 ]; then ok "$f installed, 755, same bytes"; else bad "$f missing, differs or wrong mode"; fi
done
for f in model-for agent-run; do
  d="$R/usr/local/bin/$f"
  if cmp -s "$REPO/routines/bin/$f" "$d" && [ "$(mode "$d")" = 755 ]; then ok "$f installed, 755, same bytes"; else bad "$f missing, differs or wrong mode"; fi
done
for f in routing.json adapters/__init__.py adapters/agy.py adapters/claude.py adapters/agy-settings.json; do
  d="$R/usr/local/lib/claude-routines/$f"
  if cmp -s "$REPO/lib/$f" "$d" && [ "$(mode "$d")" = 644 ]; then ok "lib/$f installed, 644, same bytes"; else bad "lib/$f missing, differs or wrong mode"; fi
done
for f in $units; do
  d="$R/etc/systemd/system/$f"
  if cmp -s "$REPO/routines/systemd/$f" "$d" && [ "$(mode "$d")" = 644 ]; then ok "$f installed, 644, same bytes"; else bad "$f missing, differs or wrong mode"; fi
done
d="$R/etc/sudoers.d/claude-sandbox-run"   # T-223: claude-agent may run only sandbox-run as root
grep -qx 'claude-agent ALL=(root) NOPASSWD: .*/usr/local/bin/sandbox-run' "$d" 2>/dev/null && [ "$(wc -l <"$d")" = 1 ] && [ "$(mode "$d")" = 440 ] && ok "sandbox-run sudoers line installed, 440" || bad "sandbox-run sudoers line missing, wrong or not 440"
d="$R/etc/needrestart/conf.d/claude.conf"
cmp -s "$REPO/routines/needrestart/claude.conf" "$d" && [ "$(mode "$d")" = 644 ] && ok "needrestart claude.conf installed, 644" || bad "needrestart claude.conf missing or differs"
# root:root on the VPS: put() must pass no owner for these
! grep -q '^owner' "$T/calls.log" && ok "no owner requested (root:root, as on the VPS)" || bad "owner requested: $(grep '^owner' "$T/calls.log")"
grep -q '^systemctl daemon-reload' "$T/calls.log" && ok "daemon-reload runs" || bad "no daemon-reload"
# the housekeeping timers that are enabled on the VPS are enabled by the installer; nothing else new
for t in claude-agent-fetch claude-clutter-clean claude-disk-guard claude-remote-update claude-session-reaper claude-wip-sweep; do
  grep -q "^systemctl enable $t.timer" "$T/calls.log" && ok "$t.timer enabled" || bad "$t.timer not enabled"
done
# a second run changes nothing
: >"$T/calls.log"; before=$(cd "$R" && find . -type f -exec cksum {} + | sort | cksum); rc=$(run)
after=$(cd "$R" && find . -type f -exec cksum {} + | sort | cksum)
[ "$rc" = 0 ] && [ "$before" = "$after" ] && ! grep -q 'wrote /.*claude-remote-serve' "$T/out" && ok "second run is idempotent" || bad "second run: rc=$rc"
# phone sessions ride out limits and wake themselves; the env lives in the unit, never in settings shared with the probes
u="$REPO/routines/systemd/claude-remote@.service"
for e in CLAUDE_CODE_RETRY_WATCHDOG=1 CLAUDE_WAKE_ON_ERROR=1 BASH_DEFAULT_TIMEOUT_MS=1200000; do
  grep -q "^Environment=.*$e" "$u" && ok "claude-remote@ sets $e" || bad "claude-remote@ lacks $e"
done
# claude-wake-on-error: exit 2 only when the error is still the newest turn entry, the unit asked for it and tries are left
wake="$REPO/routines/bin/claude-wake-on-error"
err='{"type":"assistant","isApiErrorMessage":true}'; usr='{"type":"user"}'; good='{"type":"assistant"}'; side='{"type":"user","isSidechain":true}'
wake_rc() { # wake_rc <flag> <max tries> <transcript lines...>
  local flag=$1 max=$2; shift 2; printf '%s\n' "$@" >"$T/tr.jsonl"
  printf '{"transcript_path":"%s","session_id":"s%s","error":"%s"}' "$T/tr.jsonl" "$RANDOM$RANDOM" "${WAKE_ERR:-authentication_failed}" \
    | HOME="$T/wh" CLAUDE_WAKE_ON_ERROR=$flag WAKE_WAIT_SECS=0 WAKE_MAX_TRIES=$max bash "$wake" 2>"$T/wake.err"; echo "$?"
}
wake_n=0
[ "$(wake_rc 1 2 "$usr" "$err")" = 2 ] && grep -q authentication_failed "$T/wake.err" && ok "wake: error is newest, exit 2 names the error" || bad "wake: no exit 2 on a live error"
for e in rate_limit server_error overloaded; do # every error type the settings matcher routes here gets the same retry
  [ "$(WAKE_ERR=$e wake_rc 1 2 "$usr" "$err")" = 2 ] && grep -q "$e" "$T/wake.err" && ok "wake: $e is retried and named" || bad "wake: no retry on $e"
  [ "$(WAKE_ERR=$e wake_rc 1 2 "$err" "$usr")" = 0 ] && ok "wake: $e stays out when a user typed since" || bad "wake: $e woke over a user message"
done
[ "$(wake_rc 1 2 "$usr" "$err" '{"type":"last-prompt"}' "$side" '{"type":"system"}' 'not json{')" = 2 ] && ok "wake: metadata, sidechain and a torn line do not hide the error" || bad "wake: trailing lines hid the error"
[ "$(wake_rc 1 2 "$err" "$usr")" = 0 ] && ok "wake: stays out when a user typed since" || bad "wake: woke over a user message"
[ "$(wake_rc 1 2 "$err" "$usr" "$good")" = 0 ] && ok "wake: stays out after a good turn" || bad "wake: woke after a good turn"
[ "$(wake_rc "" 2 "$usr" "$err")" = 0 ] && ok "wake: off without CLAUDE_WAKE_ON_ERROR" || bad "wake: ran without the flag"
[ "$(wake_rc 1 0 "$usr" "$err")" = 0 ] && ok "wake: stops at the try limit" || bad "wake: ignored the try limit"
# public repo: the genericised files carry no private names; the values come from routines.env (HOST_LABEL, REVIEW_KEEP, TESTDB_CONTAINER)
files=$(for f in $bins; do echo "$REPO/routines/bin/$f"; done; for f in $units; do echo "$REPO/routines/systemd/$f"; done)
# shellcheck disable=SC2086
! grep -lniE 'oplify|founderos|bachelor|bh-verify|applyqa' $files >/dev/null && ok "no private names in the housekeeping scripts or units" || bad "private name in: $(grep -lniE 'oplify|founderos|bachelor|bh-verify|applyqa' $files)"
grep -q -- '--permission-mode $mode' "$REPO/routines/bin/claude-remote-serve" && grep -q 'REMOTE_PERMISSION_MODE:-bypassPermissions' "$REPO/routines/bin/claude-remote-serve" && ok "phone sessions spawn in bypassPermissions" || bad "remote-control permission mode not passed"
grep -q 'HOST_LABEL' "$REPO/routines/bin/claude-remote-serve" && grep -q 'REVIEW_KEEP' "$REPO/routines/bin/claude-clutter-clean" && ok "host label and keep-list are read from routines.env" || bad "routines.env keys missing"
# fresh_or_die: a checkout that differs from origin's default branch (origin/HEAD, here "trunk") is refused with exit 65
G="$T/guard"; mkdir -p "$G"; git -C "$G" init -q --bare origin.git
gc() { git -C "$1" -c user.email=t@t -c user.name=t "${@:2}"; }
git -C "$G" clone -q origin.git wc 2>/dev/null; w="$G/wc"
mkdir -p "$w/claude-routines" && echo a >"$w/claude-routines/x.conf"
gc "$w" add -A && gc "$w" commit -qm init && gc "$w" push -q origin HEAD:trunk 2>/dev/null
git -C "$w" symbolic-ref refs/remotes/origin/HEAD refs/remotes/origin/trunk
grc() { ( . "$REPO/lib/agent-env.sh"; fresh_or_die "$@" ) >"$T/g.out" 2>&1; echo "$?"; }
[ "$(grc "$w/claude-routines" .)" = 0 ] && ok "guard: a checkout equal to origin/HEAD passes" || bad "guard refused a clean checkout: $(cat "$T/g.out")"
echo b >"$w/claude-routines/x.conf"
[ "$(grc "$w/claude-routines" .)" = 65 ] && grep -q 'x.conf' "$T/g.out" && ok "guard: an uncommitted change is refused and named" || bad "guard let an edited file through"
git -C "$w" checkout -q -- . && echo n >"$w/claude-routines/new.conf"
[ "$(grc "$w/claude-routines" .)" = 65 ] && grep -q 'new.conf' "$T/g.out" && ok "guard: an untracked file is refused" || bad "guard let an untracked file through"
rm "$w/claude-routines/new.conf"
git clone -q "$G/origin.git" "$G/other" 2>/dev/null && git -C "$G/other" checkout -q trunk 2>/dev/null
echo c >"$G/other/claude-routines/x.conf" && gc "$G/other" commit -qam newer && gc "$G/other" push -q origin HEAD:trunk 2>/dev/null
[ "$(grc "$w/claude-routines" .)" = 65 ] && grep -q 'origin/trunk' "$T/g.out" && ok "guard: a checkout behind origin/HEAD is refused" || bad "guard let a stale checkout through: $(cat "$T/g.out")"
[ "$(ROUTINES_ALLOW_UNMERGED=1 grc "$w/claude-routines" .)" = 0 ] && ok "guard: ROUTINES_ALLOW_UNMERGED=1 installs a branch on purpose" || bad "guard ignored ROUTINES_ALLOW_UNMERGED"
[ "$(grc "$T/defs" .)" = 0 ] && ok "guard: a folder outside git is skipped" || bad "guard refused a non-git folder"
[ -d "$R/var/log/telegram" ] && ok "telegram log folder made" || bad "no /var/log/telegram"
[ -d "$R/var/lib/claude-routines" ] && ok "run ledger folder made" || bad "no /var/lib/claude-routines"
# claude-disk-guard: fake df reports free MB from a file; each fake prune "frees" a set amount and logs itself
D="$T/dg"; mkdir -p "$D/bin"; dg="$REPO/routines/bin/claude-disk-guard"
cat >"$D/bin/df" <<'X'
#!/bin/bash
echo Avail; cat "$DG/free"
X
cat >"$D/bin/docker" <<'X'
#!/bin/bash
case "$1" in ps) [ -z "${DG_MOUNT:-}" ] || echo c1; exit ;; inspect) echo "$DG_MOUNT"; exit ;; esac
echo "docker $*" >>"$DG/calls"
case "$*" in
  "volume ls -qf dangling=true -f label=com.docker.volume.anonymous") printf '%s\n' ${DG_VOLS:-}; exit ;;
  "volume inspect -f {{.CreatedAt}} old"*) date -d '-25 hours' +%Y-%m-%dT%H:%M:%SZ -u; exit ;;
  "volume inspect -f {{.CreatedAt}} new"*) date -d '-23 hours' +%Y-%m-%dT%H:%M:%SZ -u; exit ;;
  "volume inspect -f {{.CreatedAt}} bad"*) exit 1 ;;
esac
case "$*" in "builder prune -af") add=${DG_BUILDER:-0};; "image prune -af --filter until=72h") add=${DG_IMAGE:-0};; *) add=0;; esac
echo $(( $(cat "$DG/free") + add )) >"$DG/free"
X
cat >"$D/bin/sudo" <<'X'
#!/bin/bash
case "$*" in *worktree-holds*) [ -z "${DG_HELD:-}" ]; exit ;; *rev-parse*) echo "$DG/work/r/.git"; exit ;; *"status --porcelain --ignored"*) printf '!! node_modules/\n!! apps/web/.next/\n!! next-env.d.ts\n!! src/generated/\n'; [ -z "${DG_ENV:-}" ] || echo '!! .env'; exit ;; *" rm -rf -- "*) echo "rm ${*##*rm -rf -- }" >>"$DG/calls"; "${@:4}"; exit ;; *"worktree remove "*) l=${!#}; echo "remove ${l##*/}" >>"$DG/calls"; echo $(( $(cat "$DG/free") + 6000 )) >"$DG/free"; exit ;; esac
echo "sudo $*" >>"$DG/calls"; echo $(( $(cat "$DG/free") + ${DG_NPM:-0} )) >"$DG/free"
X
chmod +x "$D/bin/"*
dgrun() { # dgrun <free MB> [env...]: run the guard with a 10G threshold, print its exit code
  local f=$1; shift; echo "$f" >"$D/free"; : >"$D/calls"
  env PATH="$D/bin:$PATH" DG="$D" DISK_GUARD_ENV=/nonexistent DISK_GUARD_LOCK="$D/lock" WORK_DIR="$D/work" DISK_GUARD_PROC="$D/proc" SCRATCH_DIR="$D/tmp" SCRATCH_USER="$(id -un)" DISK_MIN_FREE_GB=10 "$@" bash "$dg" >"$D/out" 2>&1; echo "$?"
}
[ "$(dgrun 20000)" = 0 ] && [ ! -s "$D/calls" ] && ok "disk-guard: above the threshold nothing runs" || bad "disk-guard pruned with space free: $(cat "$D/calls")"
[ "$(dgrun 1000 DG_BUILDER=15000)" = 0 ] && [ "$(cat "$D/calls")" = "docker builder prune -af" ] && ok "disk-guard: stops after build cache once back above" || bad "disk-guard: $(cat "$D/calls")"
[ "$(dgrun 1000 DG_BUILDER=2000 DG_IMAGE=9000)" = 0 ] && grep -q 'image prune -af --filter until=72h' "$D/calls" && ! grep -q npm "$D/calls" && ok "disk-guard: escalates to old unused images, not further" || bad "disk-guard escalation: $(cat "$D/calls")"
[ "$(dgrun 1000)" = 1 ] && grep -q npm "$D/calls" && grep -q 'still' "$D/out" && ok "disk-guard: exits 1 and says so when nothing regenerable is left" || bad "disk-guard end state: $(cat "$D/out")"
[ "$(dgrun 1000 DRY_RUN=1)" = 0 ] && [ ! -s "$D/calls" ] && grep -q 'would run: docker build cache' "$D/out" && ok "disk-guard: dry run changes nothing" || bad "disk-guard dry run ran: $(cat "$D/calls")"
W="$D/work/r/.claude/worktrees"; mkdir -p "$W/old1" "$W/old2" "$W/busy" "$W/fresh" "$D/proc/7"; ln -s "$W/busy" "$D/proc/7/cwd"; mkdir -p "$D/proc/8"   # 8 has no cwd, like a process that just ended
for w in old1 old2 busy; do touch "$W/$w/f"; touch -d '-5 hours' "$W/$w/f"; touch -d "-5 hours" "$W/$w"; done; touch -d '-6 hours' "$W/busy"; touch "$W/fresh/f"
[ "$(dgrun 1000)" = 0 ] && [ "$(grep -c '^remove old' "$D/calls")" = 2 ] && ! grep -qE 'remove (busy|fresh)' "$D/calls" && grep -q 'removed finished worktree' "$D/out" && ok "disk-guard: removes finished worktrees, keeps one in use and one just changed" || bad "disk-guard worktrees: $(cat "$D/calls" "$D/out")"
[ "$(dgrun 5000)" = 0 ] && [ "$(grep -c '^remove' "$D/calls")" = 1 ] && ok "disk-guard: stops removing worktrees once back above" || bad "disk-guard removed too many: $(cat "$D/calls")"
[ "$(dgrun 1000 DG_HELD=1)" = 1 ] && ! grep -q '^remove' "$D/calls" && ok "disk-guard: keeps a worktree with work that is only on this disk" || bad "disk-guard removed held work: $(cat "$D/calls")"
[ "$(dgrun 1000 DG_ENV=1)" = 1 ] && ! grep -q '^remove' "$D/calls" && ok "disk-guard: keeps a worktree with an ignored .env" || bad "disk-guard removed a .env: $(cat "$D/calls")"
[ "$(dgrun 1000 DRY_RUN=1)" = 0 ] && [ ! -s "$D/calls" ] && ok "disk-guard: dry run removes no worktree" || bad "dry run: $(cat "$D/calls")"
# idle venvs and pytest folders in /tmp go; one just made, one in use and any other file stay. Images 6h old go only below the critical mark
S="$D/tmp"; mkdir -p "$S/pytest-of-x/a" "$S/x-1/lib" "$S/x-2/venv/bin" "$S/x-3/v/lib" "$S/x-4"; touch "$S/x-1/pyvenv.cfg" "$S/x-1/notes.md" "$S/x-2/venv/pyvenv.cfg" "$S/x-3/v/pyvenv.cfg" "$S/x-4/notes.md"
printf '%s\0-m\0http.server\0' "$S/x-2/venv/bin/python" >"$D/proc/7/cmdline"; ln -s "$S/x-3/v/lib" "$D/proc/8/cwd"
mkdir -p "$D/proc/9" "$S/lib"; ln -s /nonexistent "$D/proc/9/cmdline"; touch "$S/pyvenv.cfg"   # 9 ended during the scan; a stray pyvenv.cfg does not make /tmp a venv
dgrun 1000 DG_HELD=1 >/dev/null; ! grep -q '^rm' "$D/calls" && [ -d "$S/pytest-of-x" ] && ok "disk-guard: keeps test folders changed within the idle time" || bad "disk-guard removed a fresh folder: $(cat "$D/calls")"
dgrun 1000 DG_HELD=1 DRY_RUN=1 WT_IDLE_MIN=0 >/dev/null; [ -d "$S/pytest-of-x" ] && grep -q 'would run: idle test folders' "$D/out" && ok "disk-guard: dry run keeps test folders" || bad "dry run: $(cat "$D/out")"
sleep 1; dgrun 1000 DG_HELD=1 WT_IDLE_MIN=0 >/dev/null
[ ! -e "$S/pytest-of-x" ] && [ ! -e "$S/x-1/lib" ] && [ -f "$S/x-1/notes.md" ] && [ -f "$S/x-4/notes.md" ] && [ -d "$S/lib" ] && ok "disk-guard: removes an idle venv and pytest folder, keeps files beside them" || bad "disk-guard scratch: $(cat "$D/calls" "$D/out"; find "$S")"
[ -f "$S/x-2/venv/pyvenv.cfg" ] && [ -f "$S/x-3/v/pyvenv.cfg" ] && ok "disk-guard: keeps a venv a process runs from or works in" || bad "disk-guard removed a venv in use: $(cat "$D/calls")"
rm "$D/proc/8/cwd"
grep -q 'image prune -af --filter until=6h' "$D/calls" && ok "disk-guard: unused images over 6h go" || bad "disk-guard images: $(cat "$D/calls")"
# rehearsal images stayed for days at 6-10G free: 6h-old unused images go whenever nothing cheaper reached the threshold
[ "$(dgrun 7000 DG_HELD=1 WT_IDLE_MIN=999999)" = 1 ] && grep -q 'until=6h' "$D/calls" && ok "disk-guard: above 6G free but under the threshold, unused images over 6h still go" || bad "disk-guard images: $(cat "$D/calls")"
# T-317: build output goes from every idle worktree, also one with unsaved work; source, .env and a symlinked node_modules stay
[ ! -e "$D/work" ] || mv "$D/work" "$D/work.before-t317"
mkdir -p "$D/proc/7" "$D/home/.npm/_npx/a" "$D/home/.cache/uv" "$D/home/.cache/selenium" "$D/shared"
dirty="$D/work/r/.claude/worktrees/dirty"; routine="$D/work/wt/app"; live="$D/work/wt/live"; link="$D/work/wt/link"; rv="$D/work/wt/review-pr-abc"; rvlive="$D/work/wt/review-pr-run"
for w in "$dirty" "$routine" "$live"; do mkdir -p "$w/node_modules/x" "$w/apps/web/.next" "$w/src/generated"; touch "$w/.git" "$w/work.ts" "$w/.env"; done
mkdir -p "$link/apps/web" "$rv/wt/node_modules" "$rvlive/wt"; ln -s "$D/shared" "$link/node_modules"; touch "$link/.git"
mkdir -p "$D/proc/77"; ln -s "$live/apps" "$D/proc/77/cwd"; printf 'node\0%s/x.js\0' "$rvlive" >"$D/proc/7/cmdline"
printf '7f00 r-xp 0 0 0 %s/.cache/selenium/drv\n' "$D/home" >"$D/proc/7/maps"
dgrun 1000 DG_HELD=1 DRY_RUN=1 WT_IDLE_MIN=0 AGENT_HOME="$D/home" >/dev/null
[ -d "$dirty/node_modules" ] && [ -d "$rv" ] && [ -d "$D/home/.npm/_npx" ] && ok "disk-guard: dry run keeps build output, review folders and caches" || bad "dry run removed: $(cat "$D/calls" "$D/out")"
sleep 1; dgrun 1000 DG_HELD=1 WT_IDLE_MIN=0 AGENT_HOME="$D/home" >/dev/null
[ ! -e "$dirty/node_modules" ] && [ ! -e "$dirty/apps/web/.next" ] && [ ! -e "$routine/node_modules" ] && ok "disk-guard: removes build output from idle worktrees, unsaved work or not" || bad "build output stayed: $(cat "$D/calls" "$D/out")"
[ -f "$dirty/work.ts" ] && [ -f "$dirty/.env" ] && [ -d "$dirty/src/generated" ] && [ -L "$link/node_modules" ] && [ -d "$D/shared" ] && ok "disk-guard: keeps source, .env, generated code and a symlinked node_modules" || bad "removed too much: $(find "$D/work" "$D/shared")"
[ -d "$live/node_modules" ] && [ -d "$rvlive" ] && [ -d "$D/home/.cache/selenium" ] && ok "disk-guard: keeps what a process works in, runs from or has mapped" || bad "removed something in use: $(cat "$D/out")"
[ ! -e "$rv" ] && [ ! -e "$D/home/.npm/_npx" ] && [ ! -e "$D/home/.cache/uv" ] && ok "disk-guard: removes leftover review folders and idle download caches" || bad "leftovers stayed: $(cat "$D/calls" "$D/out")"
# found by the independent check: a hand-made review worktree, a source folder named coverage, a cache a container mounts, pnpm mid-install
mkdir -p "$D/work/wt/review-pr-hand" "$dirty/src/app/coverage" "$D/home/.npm/_npx"; touch "$D/work/wt/review-pr-hand/.git"; sleep 1
printf 'pnpm\0install\0' >"$D/proc/77/cmdline"
sed -i.bak "s#'!! node_modules/#'!! src/app/coverage/\\\\n!! node_modules/#" "$D/bin/sudo"
dgrun 1000 DG_HELD=1 WT_IDLE_MIN=0 AGENT_HOME="$D/home" DG_MOUNT="$D/home/.npm" >/dev/null
[ -d "$D/work/wt/review-pr-hand" ] && ok "disk-guard: keeps a review folder that is a git worktree itself" || bad "removed a hand-made worktree: $(cat "$D/out")"
[ -d "$dirty/src/app/coverage" ] && ok "disk-guard: keeps a folder named coverage" || bad "removed coverage: $(cat "$D/out")"
[ -d "$D/home/.npm/_npx" ] && ok "disk-guard: keeps a cache a container has mounted" || bad "removed a mounted cache: $(cat "$D/out")"
! grep -q 'pnpm store prune' "$D/calls" && ok "disk-guard: no pnpm prune while pnpm runs" || bad "pruned under pnpm: $(cat "$D/calls")"
: >"$D/proc/77/cmdline"; dgrun 1000 DG_HELD=1 AGENT_HOME="$D/home" >/dev/null
grep -q 'pnpm store prune' "$D/calls" && ok "disk-guard: prunes the pnpm store when no pnpm runs" || bad "no pnpm prune: $(cat "$D/calls")"
mkdir -p "$dirty/node_modules" "$rv"; dgrun 1000 DG_HELD=1 AGENT_HOME="$D/home" >/dev/null
[ -d "$dirty/node_modules" ] && [ -d "$rv" ] && ok "disk-guard: keeps a worktree and review folder changed within the idle time" || bad "removed fresh: $(cat "$D/out")"
# claude-remote-update: a daemon started before its token was installed is restarted, only when it has no run
U="$T/ru"; mkdir -p "$U/bin" "$U/tokens" "$U/proc/50"; echo t >"$U/tokens/main"; printf 'HOME=/x\0' >"$U/proc/50/environ"
printf '#!/bin/bash\ncase "$*" in "show -p MainPID"*) echo 49;; "restart "*) echo "$*" >>"$RU/calls";; esac\n' >"$U/bin/systemctl"
printf '#!/bin/bash\ncase "$*" in *"daemon status"*) printf "pid:     50\\nbg sessions:\\n  bg workers:   %%s running (control.sock), %%s in roster.json\\n" "${RU_LIVE:-0}" "${RU_IDLE:-0}";; esac\n' >"$U/bin/sudo"; chmod +x "$U/bin/"*
rurun() { : >"$U/calls"; env PATH="$U/bin:$PATH" RU="$U" CLAUDE_TOKEN_DIR="$U/tokens" REMOTE_UPDATE_PROC="$U/proc" "$@" bash "$REPO/routines/bin/claude-remote-update" >"$U/out" 2>&1; cat "$U/calls"; }
[ "$(rurun)" = "restart claude-bgd@main" ] && ok "remote-update: an idle daemon without its token is restarted" || bad "remote-update: $(cat "$U/calls" "$U/out")"
[ -z "$(rurun RU_LIVE=1)" ] && grep -q 'busy, next night' "$U/out" && ok "remote-update: a daemon with a live run is left alone" || bad "remote-update live: $(cat "$U/out")"
[ -z "$(rurun RU_IDLE=1)" ] && ok "remote-update: a daemon with a waiting session is left alone" || bad "remote-update killed a waiting session"
printf 'CLAUDE_CODE_OAUTH_TOKEN=t\0' >"$U/proc/50/environ"; [ -z "$(rurun)" ] && ok "remote-update: a daemon with its token is left alone" || bad "remote-update restarted a good daemon"
# a Remote Control server older than its account's last sign-in is restarted once idle (claude-login marks the sign-in)
mkdir -p "$U/st"; touch -d '2026-01-02 00:00 UTC' "$U/st/alt"
printf '#!/bin/bash\ncase "$*" in list-units*) echo "claude-remote@alt:work.service loaded active running x";; "show -p MainPID"*) echo 49;; "show -p ActiveEnter"*) echo "$RU_SINCE";; is-active*) exit 1;; "restart "*) echo "$*" >>"$RU/calls";; esac\n' >"$U/bin/systemctl"
printf '#!/bin/bash\n[ "$2" = 49 ] && echo 51 || [ -n "${RU_BUSY:-}" ]\n' >"$U/bin/pgrep"; printf '#!/bin/bash\necho same\n' >"$U/bin/readlink"; chmod +x "$U/bin/"*
[ "$(rurun CLAUDE_LOGIN_STATE="$U/st" RU_SINCE='Thu 2026-01-01 00:00:00 UTC')" = "restart claude-remote@alt:work.service" ] && ok "remote-update: an idle server older than the sign-in is restarted" || bad "remote-update sign-in: $(cat "$U/out")"
[ -z "$(rurun CLAUDE_LOGIN_STATE="$U/st" RU_BUSY=1 RU_SINCE='Thu 2026-01-01 00:00:00 UTC')" ] && grep -q 'busy, next night' "$U/out" && ok "remote-update: the same server with a session is left alone" || bad "remote-update sign-in busy: $(cat "$U/out")"
[ -z "$(rurun CLAUDE_LOGIN_STATE="$U/st" RU_SINCE='Sat 2026-01-03 00:00:00 UTC')" ] && [ -z "$(rurun CLAUDE_LOGIN_STATE="$U/none" RU_SINCE='Thu 2026-01-01 00:00:00 UTC')" ] && ok "remote-update: a newer server, or no sign-in mark, is left alone" || bad "remote-update restarted a current server: $(cat "$U/out")"
# T-385: old unused unnamed volumes go, and only under disk pressure; the ls filters keep named and in-use ones out
dgrun 1000 DG_HELD=1 DG_VOLS="old1 new1 bad1 old2" >/dev/null
[ "$(grep '^docker volume rm' "$D/calls" | tr '\n' ,)" = "docker volume rm old1,docker volume rm old2," ] && grep -q 'removed unnamed volume old1' "$D/out" && ok "disk-guard: removes unused unnamed volumes over 24h old, keeps newer and unreadable ones" || bad "disk-guard volumes: $(cat "$D/calls" "$D/out")"
dgrun 1000 DG_HELD=1 DRY_RUN=1 DG_VOLS=old1 >/dev/null; ! grep -q 'volume rm' "$D/calls" && grep -q 'would run: unnamed volumes' "$D/out" && ok "disk-guard: dry run keeps volumes" || bad "disk-guard dry run volumes: $(cat "$D/calls" "$D/out")"
dgrun 20000 DG_VOLS=old1 >/dev/null; [ ! -s "$D/calls" ] && ok "disk-guard: keeps volumes while there is space" || bad "disk-guard removed volumes with space free"
! grep -v '^#' "$dg" | grep -q 'volume prune' && ok "disk-guard never bulk-prunes volumes" || bad "disk-guard bulk prunes volumes"
# T-159: agent-bot and decision-bridge.timer run only with AGENT_BOT=1 in routines.env; without it both are turned off
grep -q 'systemctl disable --now agent-bot.service decision-bridge.timer' "$T/calls-first.log" && ! grep -q 'systemctl start agent-bot' "$T/calls-first.log" \
  && ok "agent-bot: off without AGENT_BOT=1" || bad "agent-bot without AGENT_BOT: $(grep agent-bot "$T/calls-first.log")"
mkdir -p "$R/etc/claude-routines"; echo 'AGENT_BOT=1' >"$R/etc/claude-routines/routines.env"; : >"$T/calls.log"
printf '#!/bin/bash\necho claude-agent\n' >"$T/bin/id"; chmod +x "$T/bin/id"   # a claude-agent not yet in group users, on any box
rc=$(run); rm -f "$T/bin/id"
[ "$rc" = 0 ] && grep -q 'systemctl enable agent-bot.service' "$T/calls.log" && grep -q 'systemctl start agent-bot.service' "$T/calls.log" \
  && grep -q 'systemctl enable decision-bridge.timer' "$T/calls.log" && grep -q 'usermod -aG users claude-agent' "$T/calls.log" \
  && ! grep -q 'disable --now agent-bot' "$T/calls.log" && ok "agent-bot: AGENT_BOT=1 starts it and arms decision-bridge.timer" \
  || bad "agent-bot with AGENT_BOT=1 (rc=$rc): $(grep -E 'agent-bot|decision-bridge|usermod' "$T/calls.log")"
cmp -s "$REPO/routines/systemd/agent-bot.service" "$R/etc/systemd/system/agent-bot.service" && cmp -s "$REPO/routines/bin/agent-bot" "$R/usr/local/bin/agent-bot" \
  && ok "agent-bot script and unit installed byte-identical" || bad "agent-bot not installed"
! grep -niE 'oplify|founderos-vps|bachelor|pushkar' "$REPO/routines/bin/agent-bot" "$REPO/routines/systemd/agent-bot.service" "$REPO/routines/systemd/decision-bridge."* >/dev/null \
  && ok "no private names in agent-bot" || bad "private name in agent-bot files"
# T-163: agent-accounts installed; CLAUDE_PROFILES controls which claude-bgd@ units are enabled and disables unlisted idle ones
cmp -s "$REPO/routines/bin/agent-accounts" "$R/usr/local/bin/agent-accounts" && [ "$(mode "$R/usr/local/bin/agent-accounts")" = 755 ] \
  && ok "agent-accounts installed, 755, same bytes" || bad "agent-accounts missing, differs or wrong mode"
grep -q '^systemctl enable claude-bgd@main.service$' "$T/calls-first.log" \
  && grep -q '^systemctl enable claude-bgd@alt.service$' "$T/calls-first.log" \
  && grep -q '^systemctl enable claude-bgd@alt2.service$' "$T/calls-first.log" \
  && ok "default CLAUDE_PROFILES enables main, alt, alt2 daemons" \
  || bad "default daemons: $(grep claude-bgd "$T/calls-first.log")"
# One account (CLAUDE_PROFILES=main): only claude-bgd@main enabled, no alt/alt2; previously enabled idle alt unit disabled
mkdir -p "$T/defs-one" "$R/etc/systemd/system/multi-user.target.wants"
printf 'PROFILE=main\nREPO=acme\nSCHEDULE="03:04"\n' >"$T/defs-one/demo.conf"; echo demo >"$T/defs-one/demo.md"
printf 'CLAUDE_PROFILES="main"\n' >"$T/defs-one/routines.env"
cp "$T/defs-one/routines.env" "$R/etc/claude-routines/routines.env"
ln -sf /etc/systemd/system/claude-bgd@.service "$R/etc/systemd/system/multi-user.target.wants/claude-bgd@alt.service"
: >"$T/calls.log"
HOME="$T/home" PATH="$T/bin:$PATH" ROOT="$R" ROUTINES_ALLOW_UNMERGED=1 CALLS="$T/calls.log" AGENT_SETUP_ENV="$T/env" ROUTINE_CONF_DIR="$T/defs-one" \
  bash "$REPO/setup-claude-routines" >"$T/out-one" 2>&1; rc1=$?
[ "$rc1" = 0 ] && grep -q '^systemctl enable claude-bgd@main.service$' "$T/calls.log" \
  && ! grep -q '^systemctl enable claude-bgd@alt' "$T/calls.log" \
  && grep -q '^systemctl disable --now claude-bgd@alt.service$' "$T/calls.log" \
  && ok "CLAUDE_PROFILES=main enables only claude-bgd@main and disables unlisted idle alt" \
  || bad "CLAUDE_PROFILES=main (rc=$rc1): $(grep claude-bgd "$T/calls.log") $(tail -5 "$T/out-one")"
# An enabled unlisted daemon with a live session is DEFERRED, not disabled or stopped
mkdir -p "$R/proc/777" "$T/bin-defer"
printf 'CLAUDE_CONFIG_DIR=%s/home/claude-agent/.claude-alt\0' "$R" >"$R/proc/777/environ"
printf '#!/bin/bash\ncase "$*" in *"--origin transient"*) exit 1;; *"claude daemon run"*) echo 777; exit 0;; *"-P 777"*) echo 778; exit 0;; esac; exit 1\n' >"$T/bin-defer/pgrep"
chmod +x "$T/bin-defer/pgrep"
: >"$T/calls.log"
HOME="$T/home" PATH="$T/bin-defer:$T/bin:$PATH" ROOT="$R" ACTIVE_UNIT="claude-bgd@alt.service" ROUTINES_ALLOW_UNMERGED=1 CALLS="$T/calls.log" AGENT_SETUP_ENV="$T/env" ROUTINE_CONF_DIR="$T/defs-one" \
  bash "$REPO/setup-claude-routines" >"$T/out-defer" 2>&1; rcdef=$?
[ "$rcdef" = 0 ] && grep -q 'DEFERRED claude-bgd@alt.service' "$T/out-defer" \
  && ! grep -q 'disable --now claude-bgd@alt.service' "$T/calls.log" \
  && ok "unlisted active daemon with sessions is DEFERRED, not stopped" \
  || bad "deferred daemon (rc=$rcdef): $(grep -E 'DEFERRED|claude-bgd' "$T/out-defer" "$T/calls.log")"
# Refuses a conf naming an unlisted profile
printf 'PROFILE=alt\nREPO=acme\nSCHEDULE="03:04"\n' >"$T/defs-one/demo.conf"
: >"$T/calls-badp.log"
HOME="$T/home" PATH="$T/bin:$PATH" ROOT="$R" ROUTINES_ALLOW_UNMERGED=1 CALLS="$T/calls-badp.log" AGENT_SETUP_ENV="$T/env" ROUTINE_CONF_DIR="$T/defs-one" \
  bash "$REPO/setup-claude-routines" >"$T/out-badp" 2>&1; rcbp=$?
[ "$rcbp" != 0 ] && ! grep -q 'systemctl' "$T/calls-badp.log" \
  && ok "setup refuses PROFILE=alt when CLAUDE_PROFILES=main" \
  || bad "setup did not refuse unlisted PROFILE (rc=$rcbp): $(tail -3 "$T/out-badp")"
# T-277: the definitions are updated inside the same folder (a swap unmasks it in running sandboxes); a removed one goes
mkdir -p "$R/etc/claude-routines"; echo old >"$R/etc/claude-routines/demo.md"; echo gone >"$R/etc/claude-routines/old gone.conf"
ino=$(ls -di "$R/etc/claude-routines" | awk '{print $1}'); rc=$(COPY_DEFS=1 run)
[ "$rc" = 0 ] && [ "$(ls -di "$R/etc/claude-routines" | awk '{print $1}')" = "$ino" ] && ok "definitions: the folder is kept, not swapped" || bad "definitions: folder swapped (rc=$rc)"
cmp -s "$T/defs/demo.conf" "$R/etc/claude-routines/demo.conf" && cmp -s "$T/defs/demo.md" "$R/etc/claude-routines/demo.md" && [ "$(ls "$R/etc/claude-routines" | wc -l)" -eq 2 ] \
  && [ ! -e "$R/etc/claude-routines.new" ] && ok "definitions: new bytes in, removed ones gone" || bad "definitions: $(ls "$R/etc/" "$R/etc/claude-routines")"
[ "$fails" = 0 ] && echo "all ok" || { echo "$fails failed"; exit 1; }
