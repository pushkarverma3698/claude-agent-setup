"""python3 -m unittest test_scan (from this folder): the Ready section never lists a PR that cannot merge."""
import importlib.util, os, tempfile, unittest
from unittest import mock
spec = importlib.util.spec_from_file_location("scan", os.path.join(os.path.dirname(__file__), "scan.py"))
scan = importlib.util.module_from_spec(spec); spec.loader.exec_module(scan)


def pr(**kw):
    p = dict(repo="o/claude-agent-setup", number=65, title="docs: agent audit", isDraft=False, hours=170.0, baseRefName="main",
             headRefName="docs/x", red=[], known_red=[], pending=0, promote=False, body_fail=None,
             mergeStateStatus="CLEAN", url="https://example/65", additions=10, deletions=2)
    p.update(kw); return p


def facts(*prs):
    return {"at": "2026-12-07T13:08Z", "routines": [], "helpers": [], "journal": {"not_started": [], "accounts": {}},
            "stale_claims": [], "prs": list(prs)}


def sec(f, name):
    return [i[1] for i in scan.items(f) if i[0] == name]


def acct(**a):
    f = facts(); f["journal"]["accounts"] = a; return f


class StaleBlocked(unittest.TestCase):  # T-108
    def test_blocked_row_older_than_a_day_is_listed_with_its_blocker(self):
        rows = [{"task": "T-1", "status": "Blocked", "blocker": "needs founder: the DNS login", "asked": "2026-12-01T10:00Z", "updated": "2026-12-08T10:00Z"},
                {"task": "T-2", "status": "Blocked", "blocker": "needs founder: which plan?", "asked": scan.NOW.strftime("%Y-%m-%dT%H:%MZ")},
                {"task": "T-3", "status": "Not started", "updated": "2026-12-01T10:00Z"}]
        with mock.patch.object(scan, "sh", return_value=(0, scan.json.dumps(rows))):
            got = scan.stale_claims([{"project": "p"}])
        self.assertEqual([g["task"] for g in got], ["T-1"])
        f = facts(); f["stale_claims"] = got
        it = [i for i in scan.items(f) if i[1] == "blocked:p:T-1"]
        self.assertEqual(it[0][0], "decide")
        self.assertRegex(it[0][2], r"^p T-1 blocked \d+d: needs founder: the DNS login$")
        self.assertIn("T-1 blocked", scan.message(f))


class Ready(unittest.TestCase):
    def test_green_pr_with_failing_body_is_not_ready(self):  # claude-agent-setup #65, 2026-12-07
        m = scan.message(facts(pr(body_fail="merge refused: PR 65 body lacks: Not verified")))
        self.assertNotIn("Ready to merge", m)
        self.assertIn("claude-agent-setup#65 fix: PR body fails", m)

    def test_blocked_by_required_check_is_not_ready(self):
        self.assertNotIn("Ready to merge", scan.message(facts(pr(mergeStateStatus="BLOCKED"))))

    def test_clean_green_pr_goes_to_the_reviewer_not_the_founder(self):  # T-100 a, b
        f = facts(pr())
        self.assertEqual(sec(f, "review"), ["pr:o/claude-agent-setup#65"])
        self.assertIn("all 0 routines ran", scan.message(f))
        self.assertIn(("kick", "kick:pr-review"), [(i[0], i[1]) for i in scan.items(f)])

    def test_running_checks_are_not_ready_or_broken(self):
        m = scan.message(facts(pr(pending=2)))
        self.assertNotIn("Ready to merge", m); self.assertNotIn("not mergeable", m)


class Promotion(unittest.TestCase):  # T-56: a routine asked for a release while the promotion was draft and red
    def test_draft_promotion_is_broken_not_a_decision(self):
        m = scan.message(facts(pr(promote=True, isDraft=True, hours=3.0)))
        self.assertIn("Broken", m); self.assertIn("promotion is a draft", m)
        self.assertNotIn("Needs you", m); self.assertNotIn("release", m)

    def test_red_promotion_is_broken_with_the_failing_check(self):
        m = scan.message(facts(pr(promote=True, isDraft=True, red=["lint"])))
        self.assertIn("fix CI (lint)", m); self.assertNotIn("Ready to merge", m)

    def test_green_ready_promotion_is_a_release(self):
        f = facts(pr(promote=True))
        self.assertEqual(sec(f, "review"), ["pr:o/claude-agent-setup#65"]); self.assertNotIn("release", scan.message(f))


class DriftAndLeaks(unittest.TestCase):
    def test_big_builder_pr_is_flagged_as_drift(self):
        f = facts(pr(additions=500))
        self.assertIn("drift: 502 lines", [i[2] for i in scan.items(f) if i[0] == "review"][0]); self.assertNotIn("drift", scan.message(f))

    def test_promotion_is_not_drift(self):
        self.assertNotIn("drift", " ".join(i[2] for i in scan.items(facts(pr(additions=5000, promote=True)))))

    def test_no_email_phone_upi_or_token_in_message(self):
        m = scan.message(facts(pr(red=["x"], title="t", url="call +44 7700 900123 or a.b@example.com pay me@examplebank ghp_abcdefghij1234567890")))
        for leak in ("7700", "example.com", "examplebank", "ghp_"):
            self.assertNotIn(leak, m)


class Dedupe(unittest.TestCase):
    def test_item_sent_this_morning_is_folded_in_the_evening(self):
        f = facts(pr(red=["lint"]))
        seen = scan.mark_sent(f, {}, "2026-12-07")
        m = scan.message(f, seen, "2026-12-07")
        self.assertNotIn("fix CI", m); self.assertIn("Unchanged since this morning: 1", m)

    def test_next_day_shows_it_again(self):
        f = facts(pr(red=["lint"])); seen = scan.mark_sent(f, {}, "2026-12-07")
        self.assertIn("fix CI", scan.message(f, seen, "2026-12-08"))


class Accounts(unittest.TestCase):
    def test_billing_and_usage_go_to_broken(self):
        m = scan.message(acct(main={"subscription unusable": 4}, alt2={"out of usage": 29}))
        self.assertIn("account main: pay the subscription", m); self.assertIn("account alt2 out of usage 29x", m)

    def test_message_carries_only_money_access_and_breakage(self):  # T-100 b
        f = acct(main={"subscription unusable": 4}, alt={"login expired": 2})
        f["prs"] = [pr(), pr(number=7, isDraft=True, hours=40.0), pr(number=8, red=["test"])]
        its = scan.items(f)
        self.assertEqual({i[0] for i in its}, {"decide", "broken", "review", "builder", "kick", "evidence"})
        m = scan.message(f)
        for gone in ("merge", "finish or close", "Ready"):
            self.assertNotIn(gone, m)
        self.assertIn("2 for you, 1 broken", m)


def idle(**kw):
    p = dict(project="widgets-api", kind="NEW", task="T-5", next_step="", waits=False, kick=True); p.update(kw); return p


class Idle(unittest.TestCase):  # T-100 c, d
    def test_idle_project_with_usage_left_is_rekicked_once(self):
        f = facts(); f["idle"] = [idle()]
        self.assertEqual([i[3] for i in scan.items(f) if i[0] == "kick"], ["claude-routine widgets-api"])
        self.assertNotIn("re-kick", scan.message(f))
        with tempfile.TemporaryDirectory() as d, mock.patch.object(scan, "MARK_DIR", d):
            open(os.path.join(d, "supervisor.kick-widgets-api-2026-12-07"), "w").close()
            self.assertEqual([i for i in scan.items(f) if i[0] == "kick"], [])

    def test_no_kick_when_run_is_live(self):
        f = facts(); f["idle"] = [idle(kick=False)]
        self.assertEqual(sec(f, "kick"), [])

    def test_usage_left(self):
        self.assertFalse(scan.usage_left(["alt", "main"], {"alt": {"out of usage": 5}, "main": {"login expired": 1}}))
        self.assertTrue(scan.usage_left(["alt", "main"], {"alt": {"out of usage": 5}}))

    def test_leftover_waiting_on_outside_fact_is_parked_not_kicked(self):
        step = "one live row answered end to end (needs widgets-app T-12 public address)"
        self.assertTrue(scan.waits_outside(step)); self.assertTrue(scan.waits_outside("retry after 2026-12-20"))
        self.assertFalse(scan.waits_outside("prod outcome (post-deploy): rows > 0 on 5 of 7 days"))
        f = facts(); f["idle"] = [idle(kind="LEFTOVER", task="T-37", next_step=step, waits=True)]
        its = scan.items(f)
        self.assertEqual([i[0] for i in its], ["park"]); self.assertIn("tracker park T-37 --project widgets-api --note", its[0][3])

    def test_merged_leftover_waiting_on_prod_goes_to_tracker_wait(self):  # T-89
        f = facts(); f["idle"] = [idle(kind="LEFTOVER", task="T-38", next_step="retry after 2026-12-20", waits=True, pr="#55")]
        its = scan.items(f)
        self.assertEqual([i[0] for i in its], ["park"])
        self.assertTrue(its[0][3].startswith("tracker wait T-38 --project widgets-api --pr 55 --check 'retry after 2026-12-20' --from 2026-12-20 ||"), its[0][3])
        self.assertIn("|| tracker park T-38", its[0][3])


class Evidence(unittest.TestCase):  # T-100 e
    def test_daily_counts_per_account_become_notes_on_the_three_cards(self):
        f = acct(alt={"out of usage": 4}, main={"subscription unusable": 2, "login expired": 1})
        acts = {i[1]: i[3] for i in scan.items(f) if i[0] == "evidence"}
        self.assertEqual(set(acts), {"evidence:T-90", "evidence:T-98", "evidence:T-92"})
        self.assertIn("tracker note T-90", acts["evidence:T-90"]); self.assertIn("alt 4", acts["evidence:T-90"])
        self.assertIn("--project agent-setup --label Evidence", acts["evidence:T-98"])
        with tempfile.TemporaryDirectory() as d, mock.patch.object(scan, "MARK_DIR", d):
            open(os.path.join(d, "supervisor.evidence-T-90-2026-12-07"), "w").close()
            self.assertNotIn("evidence:T-90", [i[1] for i in scan.items(f)])

    def test_all_green_is_one_line(self):
        self.assertEqual(len(scan.message(facts()).splitlines()), 1)

    def test_at_most_15_lines(self):
        many = facts(*[pr(number=i, red=["test"]) for i in range(40)])
        self.assertLessEqual(len(scan.message(many).splitlines()), 15)


if __name__ == "__main__":
    unittest.main()
