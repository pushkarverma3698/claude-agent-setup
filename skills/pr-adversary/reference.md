# pr-adversary: steps 6b and 6c in full

Loaded from SKILL.md for UI changes (6b) and when writing the outcome probe (6c).

## 6b. Browser evidence — run the product, or say you didn't

"NOT VERIFIED — needs a real run" is honest, but on a front-end repository it was also the end of
the sentence: a front-end PR was cleared with the visual behaviour never
looked at. There is now a gate that starts the app and renders it, so that answer is only
acceptable when the gate genuinely could not run.

**First, look for the evidence that was already gathered.** A gate run may already have posted a PR comment containing the marker `<!-- app-evidence -->`:

```bash
gh pr view <N> --json comments --jq '[.comments[] | select(.body | contains("<!-- app-evidence -->")) | .body] | .[-1] // "NO APP EVIDENCE COMMENT"'
```

Read the whole pack, including its **Coverage** line. A pack that rendered two public pages of a
thirty-screen product is evidence about two pages, and a review that quotes its ✅ without its
coverage note has laundered a narrow check into a broad claim.

**If there is no pack and the change touches a UI**, run it yourself:

```bash
# the project's own browser QA script, if its facts file names one (it starts the app and renders it):
cd /opt/review/<repo> && git fetch -q origin main && git checkout -q --detach origin/main \
  && <qa script> --dir <the PR checkout> --out /tmp/app-qa-manual --changed-from origin/<base>
```

Run the tool from the review clone, never from the live prod tree (`/opt/<repo>`; deploy owns it).

Exit `0` clean · `1` blocking (or the app does not build/start) · `3` not applicable.

**If it cannot run at all** — no recipe for this repository, or it failed to start — say so in the
review body in those words, naming which of the two it was. Do not write a bare "NOT VERIFIED";
write *why*, because "this repo has no recipe in `src/tools/browser/app-recipes.ts`" is a fixable
sentence and "not verified" is not.

A `boot-build` or `boot-start` row is a **BLOCKER** on its own: a branch whose app does not start
has not been verified by anything, however green its unit tests are.

## 6c. Outcome probe — try to break the claim the way a user would

Tests show the code ran. They rarely show the outcome. For every backend, API, bot or pipeline
change, run at least one probe on the PR head that a user (or an attacker) would run, and paste
the request and the response in the review.

- Write the probe from the task's goal, not from the PR's own tests. Ask "what would I do to show
  this is still broken?" A PR on an account-enumeration fix changed the
  unknown-email reply, but a known email with a wrong password still answered "Invalid password.
  4 attempt(s) remaining": one request told the two apart. The review checked the tests and
  missed it.
- When the claim is "these two answers are now the same" or "this no longer happens", send both
  cases and diff them. Compare against the base branch when the outcome is a change.
- Run it, best first: a throwaway test next to the repo's own integration tests, run with CI's
  command and not committed · the app's dev server or compose stack · a read-only call to prod.
- Probe the siblings. The same bug usually lives in 2–3 places (sign-in, OTP, reset; create,
  update, import). Probe each one the task names and the obvious neighbours.
- A probe showing the outcome did not move is a **BLOCKER**, whatever CI says. If you could not
  run one, say why in one line and do not clear the PR: hand it back as `needs a real run`.
- Every BLOCKER you post names the probe the fixer must run to prove the fix, so the next round is
  judged by the same probe.
