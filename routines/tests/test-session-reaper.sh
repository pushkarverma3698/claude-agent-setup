#!/bin/bash
# Runs routines/bin/claude-session-reaper's routine-run section against a fake claude and claude-profile-env.
# No network, no root, no tokens. The other sections find nothing off the VPS (no /home/claude-agent, no claude.slice).
# Usage: bash routines/tests/test-session-reaper.sh
set -uo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REAPER="$HERE/../bin/claude-session-reaper"
[ ! -d /home/claude-agent ] || { echo "skip: run this off the VPS (it would see the real sessions)"; exit 0; }
T=$(mktemp -d); trap 'rm -r -- "$T"' EXIT
fails=0
ok()  { echo "ok   $1"; }
bad() { echo "FAIL $1"; fails=$((fails+1)); }
mkdir -p "$T/bin"

# timeout: the laptop has none; the reaper's 60 s cap is not under test
printf '#!/bin/bash\nshift; exec "$@"\n' >"$T/bin/timeout"
# claude: `agents --json --all` prints the profile's agents.json; `stop <id>` logs "<profile> <id>"
cat >"$T/claude" <<'EOS'
#!/bin/bash
case "$1" in
  agents) cat "$CLAUDE_CONFIG_DIR/agents.json" ;;
  stop) [ -z "${STOP_FAILS:-}" ] || exit 1; echo "$(basename "$CLAUDE_CONFIG_DIR") $2" >>"$FAKE/stops"; echo "stopped $2" ;;
esac
EOS
# claude-profile-env: each profile has its own config dir; a bgd-down-<p> file makes bgd_ready refuse, as the real one does
cat >"$T/profile-env" <<'EOS'
export CLAUDE_CONFIG_DIR="$FAKE/$1"; claude="$T/claude"
bgd_ready() { [ ! -e "$FAKE/bgd-down-$1" ] || { echo "claude-bgd@$1 is not running" >&2; exit 69; }; }
EOS
chmod +x "$T/bin/"* "$T/claude"
export T

now=$(date +%s)
ago() { echo $(( (now - $1 * 60) * 1000 )); }   # ago <minutes> -> startedAt ms
run_json() { # run_json <id> <state> <minutes since start> [name] [pid]
  printf '{"pid":%s,"id":"%s","kind":"background","sessionId":"%s-sess","name":"%s","state":"%s","startedAt":%s}' \
    "${5:-4242}" "$1" "$1" "${4:-routine: demo 2026-12-01 03:04 UTC}" "$2" "$(ago "$3")"
}
fresh() { FAKE="$T/$1"; export FAKE; mkdir -p "$FAKE/main" "$FAKE/alt" "$FAKE/home"; echo '[]' >"$FAKE/main/agents.json"; echo '[]' >"$FAKE/alt/agents.json"; }
reap() { # reap [env…]: the whole reaper with the fakes; output in $FAKE/out
  env HOME="$FAKE/home" PATH="$T/bin:$PATH" REAPER_AS_SELF=1 REAPER_PROFILE_ENV="$T/profile-env" REAPER_PROFILES="main alt" SWEEP_STATE_DIR="$FAKE/sweep" \
    IDLE_HOURS=6 JOB_HOURS=100000 PRESSURE_PCT=101 "$@" bash "$REAPER" >"$FAKE/out" 2>&1
}
stopped() { grep -qx "$1" "$FAKE/stops" 2>/dev/null; }

fresh basic
echo "[$(run_json d1 done 45),$(run_json b1 blocked 45),$(run_json d2 done 10),$(run_json w1 working 120),$(run_json h1 done 120 'handover: x 12-01 10:00'),$(run_json s1 done 120 'routine: demo 2026-11-30 03:04 UTC' null)]" >"$FAKE/main/agents.json"
echo "[$(run_json w2 working 420),$(run_json u1 '' 60)]" >"$FAKE/alt/agents.json"
reap
stopped "main d1" && ok "done run idle 45 min is stopped" || bad "done run idle 45 min not stopped: $(cat "$FAKE/out")"
stopped "main b1" && ok "blocked run idle 45 min is stopped" || bad "blocked run idle 45 min not stopped"
! stopped "main d2" && ok "done run idle 10 min is kept" || bad "done run idle 10 min was stopped"
! stopped "main w1" && ok "working run idle 2h is kept" || bad "working run idle 2h was stopped"
stopped "alt w2" && ok "working run idle 7h is stopped, under its own profile" || bad "working run idle 7h not stopped as alt"
! stopped "alt u1" && ok "run with no state idle 1h is kept (only IDLE_HOURS applies)" || bad "run with no state idle 1h was stopped"
! stopped "main h1" && ok "handover session is left to the daemon" || bad "handover session was stopped"
! stopped "main s1" && ok "run with no pid (already stopped) is not stopped again" || bad "stopped run was stopped again"
grep -q '^reaper: 3 routine runs stopped' "$FAKE/out" && ok "count line says 3" || bad "count line: $(grep 'routine runs' "$FAKE/out")"
grep -q '^stopped routine run d1 (main, done, no activity 4[45] min)' "$FAKE/out" && ok "journal line names the run, profile, state and idle time" \
  || bad "journal line: $(grep 'routine run d1' "$FAKE/out")"
m() { [ -e "$FAKE/sweep/dead-$1" ]; }
m d1 && m b1 && m w2 && ! m d2 && ! m w1 && ! m s1 && ok "each stopped run has routine-sweep's dead-<id> marker, kept runs have none" \
  || bad "markers: $(ls "$FAKE/sweep" 2>/dev/null | tr '\n' ' ')"
grep -qF 'notify "dead-$id"' "$HERE/../bin/routine-sweep" && ok "routine-sweep skips a run by the same dead-<id> marker" \
  || bad "routine-sweep no longer uses dead-<id> markers; the reaper's stops would send 'died' messages"

fresh stop-fails
echo "[$(run_json d1 done 45)]" >"$FAKE/main/agents.json"
reap STOP_FAILS=1
grep -q '^could not stop routine run d1 (main, done)' "$FAKE/out" && grep -q '^reaper: 0 routine runs stopped' "$FAKE/out" \
  && ok "a failed claude stop is logged and not counted" || bad "stop failure: $(grep 'routine run' "$FAKE/out")"
[ ! -e "$FAKE/sweep/dead-d1" ] && ok "a failed stop removes its marker, so a later real death is still reported" || bad "marker left after failed stop"

fresh mark-fails
echo "[$(run_json d1 done 45)]" >"$FAKE/main/agents.json"
reap SWEEP_STATE_DIR=/dev/null/sweep
! stopped "main d1" && grep -q '^could not mark routine run d1 (main, done) for routine-sweep, not stopped' "$FAKE/out" \
  && ok "no marker, no stop: the run is kept rather than risk a false 'died' message" || bad "mark-fails: stops=$(cat "$FAKE/stops" 2>/dev/null) $(grep 'routine run' "$FAKE/out")"

fresh threshold
echo "[$(run_json d1 done 45)]" >"$FAKE/main/agents.json"
reap ROUTINE_IDLE_MIN=60
! stopped "main d1" && ok "ROUTINE_IDLE_MIN=60 keeps a run idle 45 min" || bad "ROUTINE_IDLE_MIN ignored"

fresh dry
echo "[$(run_json d1 done 45)]" >"$FAKE/main/agents.json"
reap DRY_RUN=1
[ ! -e "$FAKE/stops" ] && [ ! -e "$FAKE/sweep" ] && grep -q '^would stop routine run d1 (main, done' "$FAKE/out" && ok "DRY_RUN=1 lists and stops or marks nothing" \
  || bad "DRY_RUN: $(cat "$FAKE/stops" 2>/dev/null) / $(grep 'routine run' "$FAKE/out")"

fresh bgd-down
echo "[$(run_json d1 done 45)]" >"$FAKE/main/agents.json"; echo "[$(run_json d2 done 45)]" >"$FAKE/alt/agents.json"; : >"$FAKE/bgd-down-main"
reap
! stopped "main d1" && stopped "alt d2" && ok "a profile whose claude-bgd is down is skipped, the others still run" \
  || bad "bgd down: stops=$(cat "$FAKE/stops" 2>/dev/null)"

# Activity is the newest timestamped transcript entry (main log or a subagent log), not the file's mtime.
iso() { jq -nr --argjson t $(( now - $1 * 60 )) '$t | todate | sub("Z$"; ".123Z")'; }   # iso <minutes ago>
entry() { printf '{"type":"assistant","timestamp":"%s","message":{"role":"assistant"}}\n' "$(iso "$1")"; }
meta() { printf '{"type":"custom-title","customTitle":"routine: demo"}\n{"type":"mode","mode":"normal"}\n'; }
fresh activity
echo "[$(run_json d1 done 120),$(run_json d2 done 120),$(run_json d3 done 120),$(run_json w1 working 600)]" >"$FAKE/main/agents.json"
P="$FAKE/main/projects/-home-claude-agent-work"; mkdir -p "$P/d3-sess/subagents"
{ entry 110; entry 5; meta; } >"$P/d1-sess.jsonl"                 # a real entry 5 min ago
{ entry 110; entry 90; meta; meta; } >"$P/d2-sess.jsonl"           # mtime now, but only metadata since 90 min ago
{ entry 110; meta; } >"$P/d3-sess.jsonl"; entry 3 >"$P/d3-sess/subagents/agent-a1.jsonl"   # a subagent wrote 3 min ago
{ entry 590; entry 400; meta; } >"$P/w1-sess.jsonl"                # "working", nothing for 400 min
reap
! stopped "main d1" && ok "done run with an entry 5 min ago is kept" || bad "recent transcript entry ignored"
stopped "main d2" && ok "done run whose file was just touched by metadata only is stopped" || bad "metadata re-append kept it alive: $(cat "$FAKE/out")"
! stopped "main d3" && ok "a subagent entry 3 min ago counts as activity" || bad "subagent log ignored"
stopped "main w1" && ok "working run with no entry for 400 min is stopped (IDLE_HOURS=6)" || bad "stale working run kept"

echo; [ $fails -eq 0 ] && echo "all passed" || echo "$fails failed"
exit $fails
