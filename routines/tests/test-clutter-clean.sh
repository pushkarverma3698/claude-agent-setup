#!/bin/bash
# claude-clutter-clean (T-72): an idle worktree only, and only regenerable caches no process uses. Functions are cut out of the script.
set -uo pipefail
B="$(cd "$(dirname "$0")/../bin" && pwd)/claude-clutter-clean"; T=$(mktemp -d); T=$(cd "$T" && pwd -P); trap 'rm -r -- "$T"' EXIT
fail=0; ok() { echo "ok   $1"; }; bad() { echo "FAIL $1"; fail=1; }
eval "$(sed -n '/^idle_wt()/,/^}/p;/^cache_clean()/,/^}/p' "$B")"
export PROC_DIR="$T/proc"; mkdir -p "$PROC_DIR/1"; ln -s "$T" "$PROC_DIR/1/cwd"; : >"$PROC_DIR/1/maps"; : >"$PROC_DIR/1/cmdline"
w="$T/wt"; mkdir -p "$w/src" "$w/node_modules"; echo x >"$w/src/a"; old() { find "$w" -exec touch -t 202001010000 {} +; }
idle_wt "$w" && bad "a fresh worktree is busy" || ok "a fresh worktree is busy"
old; idle_wt "$w" && ok "an old one is idle" || bad "an old one is idle"
touch "$w/node_modules/x"; touch -t 202001010000 "$w"; idle_wt "$w" && ok "node_modules does not count" || bad "node_modules does not count"
old; touch "$w/src/a"; idle_wt "$w" && bad "one changed file keeps it" || ok "one changed file keeps it"
old; mkdir "$PROC_DIR/2"; ln -s "$w/src" "$PROC_DIR/2/cwd"; idle_wt "$w" && bad "a process inside keeps it" || ok "a process inside keeps it"
h="$T/home"; mkdir -p "$h/.npm/_npx/a" "$h/.cache/uv" "$h/.cache/other" "$h/.cache/ms-playwright/chromium-1" "$h/.cache/ms-playwright/chromium-2" "$h/.cache/ms-playwright/chromium-3"
touch -t 202001010000 "$h/.cache/ms-playwright/chromium-1" "$h/.cache/ms-playwright/chromium-3"; echo "$h/.cache/ms-playwright/chromium-3/chrome" >"$PROC_DIR/1/maps"
dry=1; cache_clean "$h" >"$T/out"; [ -d "$h/.npm/_npx/a" ] && grep -q "would remove cache $h/.cache/uv" "$T/out" && ok "dry run changes nothing" || bad "dry run: $(cat "$T/out")"
dry=0; cache_clean "$h" >/dev/null
[ ! -e "$h/.npm/_npx" ] && [ ! -e "$h/.cache/uv" ] && [ ! -e "$h/.cache/ms-playwright/chromium-1" ] && ok "unused caches go" || bad "unused caches go"
[ -d "$h/.cache/other" ] && [ -d "$h/.cache/ms-playwright/chromium-2" ] && [ -d "$h/.cache/ms-playwright/chromium-3" ] && ok "others, new and running browsers stay" || bad "others, new and running browsers stay"
[ $fail = 0 ] && echo "all ok"; exit $fail
