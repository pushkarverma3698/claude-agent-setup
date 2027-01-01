#!/usr/bin/env python3
"""T-331: a question the founder already answered is not asked again. `tracker answered TEXT` says whether a card records his
answer to what TEXT asks about; `tracker block --needs founder` and `tracker needs` use the same check.
No network, stdlib only. Usage: python3 routines/tests/test_tracker_answered.py
"""
import datetime as dt
import json
import os
import subprocess
import sys
import unittest

from test_tracker_audit import HEADER, TRACKER, AuditSandbox, row

ASK = "oplify-admin#71 (promote beta to production) is green, but the production deploy fails: secrets PROD_EC2_HOST, PROD_EC2_KEY are not set"
ASKED = "Problem: add PROD_EC2_HOST and PROD_EC2_KEY to Actions secrets so promotion #71 can deploy."
DAY = (dt.date.today() - dt.timedelta(days=2)).isoformat()
TAP = f"Answer {DAY}: founder on Telegram, asked \"add the secrets?\": We will keep it on staging as of now because it is of our own use"
ASK_HEADER = HEADER + ["Asked", "Default", "Reversible", "Class", "Cause"]


class TestAnswered(AuditSandbox):
    def answered(self, text=ASK):
        return self.run_tracker("answered", text, "--project", "proj-a")

    def test_01_a_later_answer_on_the_card_says_so(self):
        self.put_csv([row("T-4", "Production secrets", status="Done", Notes=f"{ASKED}\n{TAP}")])
        r = self.answered()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("T-4", r.stdout)
        self.assertIn("keep it on staging", r.stdout)

    def test_02_no_answer_means_the_question_is_still_asked(self):
        self.put_csv([row("T-4", "Production secrets", status="Blocked", Notes=ASKED)])
        self.assertEqual(self.answered().returncode, 1)

    def test_03_an_answer_older_than_the_question_does_not_count(self):
        self.put_csv([row("T-4", "Other", Notes=f"{TAP}\n{ASKED}")])
        self.assertEqual(self.answered().returncode, 1)

    def test_04_a_default_taken_or_auto_release_is_not_his_answer(self):
        notes = f"{ASKED}\nAnswer 2026-12-26: keep it (default taken, no reply in 72h)\nAnswer 2026-12-27: auto-released: #71 Done"
        self.put_csv([row("T-4", "Production secrets", Notes=notes)])
        self.assertEqual(self.answered().returncode, 1)

    def test_04b_an_agent_or_triage_answer_is_not_his(self):
        # T-331's own card: triage wrote `Answer ...: No decision needed`, which is not the founder
        notes = f"{ASKED}\nAnswer {DAY}: No decision needed: filed Blocked by a false match (triage {DAY})"
        self.put_csv([row("T-331", "Routines keep asking", Notes=notes)])
        self.assertEqual(self.answered().returncode, 1)

    def test_04c_one_shared_word_is_not_enough(self):
        self.put_csv([row("T-50", "Fix GITHUB_TOKEN rotation", Notes=f"Problem: rotate it\nAnswer {DAY}: founder on Telegram: yes")])
        self.assertEqual(self.answered("GITHUB_TOKEN expired, make a new one").returncode, 1)
        self.assertEqual(self.answered("PR #12 needs STRIPE_KEY").returncode, 1)

    def test_04d_a_bare_pr_number_is_not_a_match(self):
        self.put_csv([row("T-50", "Merge", PR="#300", Notes=f"Problem: merge it\nAnswer {DAY}: founder on Telegram: after Friday")])
        self.assertEqual(self.answered("PR #300 needs the new STRIPE_KEY set").returncode, 1)

    def test_04e_an_old_answer_is_asked_again(self):
        old = (dt.date.today() - dt.timedelta(days=45)).isoformat()
        self.put_csv([row("T-4", "Production secrets", Notes=f"{ASKED}\nAnswer {old}: founder on Telegram: keep it on staging")])
        self.assertEqual(self.answered().returncode, 1)

    def test_04f_an_answer_in_another_project_counts(self):
        self.write_conf("proj-b", tracker_repo="acme/tracker-b")
        self.put_csv([row("T-1", "Other")])
        self.put_csv([row("T-4", "Production secrets", status="Done", Notes=f"{ASKED}\n{TAP}")], tracker_repo="acme/tracker-b")
        r = self.answered()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("T-4", r.stdout)

    def test_04g_filter_replaces_an_answered_needs_you_line_once(self):
        self.put_csv([row("T-4", "Production secrets", status="Done", Notes=f"{ASKED}\n{TAP}")])
        report = f"Built 2 cards\naccess: {ASK}\nNeeds you: {ASK}\naccess: pick a logo colour for the site"
        r = subprocess.run([sys.executable, TRACKER, "answered", "--filter", "--project", "proj-a"], input=report, cwd=self.cwd, env=self.env,
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.count("Held by your choice"), 1, r.stdout)
        self.assertNotIn("PROD_EC2_HOST", r.stdout)
        self.assertIn("Built 2 cards", r.stdout)
        self.assertIn("pick a logo colour", r.stdout)

    def test_04h_a_tap_that_parked_the_row_is_his_answer(self):
        blocker = f"parked {DAY}: founder on Telegram, asked \"set PROD_EC2_HOST, PROD_EC2_KEY\": keep it on staging"
        self.put_csv([row("T-4", "Promote admin", status="Parked", Blocker=blocker, Notes="Problem: promote it")])
        self.assertEqual(self.answered().returncode, 0)

    def test_04i_a_different_question_about_the_same_pr_is_still_asked(self):
        self.put_csv([row("T-4", "Merge oplify-admin#71", Notes=f"Problem: oplify-admin#71 waits\nAnswer {DAY}: founder on Telegram: merge it after Friday")])
        r = self.answered("oplify-admin#71 drops the legacy users table, approve?")
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertEqual(self.answered("PR#71 drops the legacy users table").returncode, 1)
        self.put_csv([row("T-5", "Promote", status="Building", Holder="vps:r1:a1b2c3")])
        r = self.run_tracker("block", "T-5", "oplify-admin#71 drops the legacy users table, approve?", "--needs", "founder", "--class", "irreversible",
                             "--default", "wait", "--project", "proj-a")
        self.assertNotIn("already answered", r.stderr)

    def test_04j_the_question_quoted_in_the_tap_is_matched_too(self):
        tap = f'Answer {DAY}: founder on Telegram, asked "set PROD_EC2_HOST, PROD_EC2_KEY": keep it on staging'
        self.put_csv([row("T-4", "Promote admin", Notes=f"Problem: promote it\n{tap}")])
        self.assertEqual(self.answered().returncode, 0)

    def test_04k_bullets_under_a_you_need_to_line_go_with_it(self):
        self.put_csv([row("T-4", "Production secrets", status="Done", Notes=f"{ASKED}\n{TAP}")])
        report = "Built 1 card\nYou need to: add the production server secrets so the release can go live.\n\u2022 PROD_EC2_HOST, PROD_EC2_KEY are not set\nDone."
        r = subprocess.run([sys.executable, TRACKER, "answered", "--filter", "--project", "proj-a"], input=report, cwd=self.cwd, env=self.env,
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("PROD_EC2", r.stdout)
        self.assertNotIn("You need to", r.stdout)
        self.assertIn("Held by your choice", r.stdout)
        self.assertIn("Done.", r.stdout)

    def test_04l_a_later_founder_line_that_reverses_the_answer_keeps_the_ask(self):
        # the real oplify-admin T-4 shape: a staging answer, then a `Founder <date>` line putting admin in production
        later = "Founder 2026-12-29 put admin in production. This replaces his 2026-12-25 'stay on staging' answer."
        self.put_csv([row("T-4", "Production secrets", status="Done", Notes=f"{ASKED}\n{TAP}\n{later}")])
        self.assertEqual(self.answered().returncode, 1)

    def test_04m_a_later_answer_line_in_any_form_replaces_the_older_one(self):
        self.put_csv([row("T-4", "Production secrets", status="Done", Notes=f"{ASKED}\n{TAP}\nAnswer 2099-01-01: unparseable")])
        self.assertEqual(self.answered().returncode, 1)

    def test_04n_a_different_question_under_the_same_label_is_still_sent(self):
        self.put_csv([row("T-4", "Promote oplify-admin#71", status="Done", Notes=f"{ASKED}\n{TAP}")])
        out = self.filter("Needs you:\n- add PROD_EC2_HOST, PROD_EC2_KEY for oplify-admin#71\n- oplify-admin#71 drops the legacy users table, approve?\n- rotate PROD_EC2_KEY, it leaked in a log\nDone.")
        self.assertIn("- oplify-admin#71 drops the legacy users table, approve?", out)
        self.assertIn("- rotate PROD_EC2_KEY, it leaked in a log", out)
        self.assertNotIn("add PROD_EC2_HOST", out)

    def test_04o_an_inline_label_keeps_one_colon(self):
        self.put_csv([row("T-4", "Production secrets", status="Done", Notes=f"{ASKED}\n{TAP}")])
        out = self.filter("access: add PROD_EC2_HOST, PROD_EC2_KEY for oplify-admin#71\n- oplify-admin#71 drops the legacy users table, approve?")
        self.assertIn("access:\n", out)
        self.assertNotIn("::", out)

    def test_04p_the_blocked_alert_over_ssh_asks_for_no_filter(self):
        ssh = os.path.join(self.bin, "ssh")
        with open(ssh, "w") as f:
            f.write('#!/bin/sh\necho "$@" >> "$0.args"\ncat >/dev/null\necho logged\n')
        os.chmod(ssh, 0o755)
        self.write_conf("proj-a", extra="NOTIFY_CMD=/nonexistent/claude-notify\n")
        self.put_csv([row("T-5", "Promote", status="Building", Notes="x")])
        self.run_tracker("block", "T-5", ASK, "--needs", "stakeholder", "--default", "wait", "--project", "proj-a")
        with open(ssh + ".args") as f:
            self.assertIn("--no-filter", f.read())

    def test_05_an_answer_about_something_else_does_not_hide_the_question(self):
        self.put_csv([row("T-9", "Logo colour", Notes="Problem: pick a logo colour.\nAnswer 2026-12-25: founder on Telegram: blue")])
        self.assertEqual(self.answered().returncode, 1)

    def test_06_block_still_writes_an_answered_ask(self):
        # T-331 boundary: tracker block is not filtered. A founder ask carrying secret names never passes card_problem, so a stakeholder ask does the write.
        self.put_csv([row("T-4", "Production secrets", status="Done", Notes=f"{ASKED}\n{TAP}"),
                      row("T-5", "Promote", status="Building", Notes="Promotion waits on PROD_EC2_HOST")])
        r = self.run_tracker("block", "T-5", ASK, "--needs", "stakeholder", "--default", "wait", "--project", "proj-a")
        self.assertNotIn("already answered", r.stderr)
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertEqual(self.read_rows()["T-5"]["Status"], "Blocked")

    def filter(self, report):
        r = subprocess.run([sys.executable, TRACKER, "answered", "--filter", "--project", "proj-a"], input=report, cwd=self.cwd, env=self.env,
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout

    def test_06b_an_open_bullet_under_the_same_label_is_kept(self):
        self.put_csv([row("T-4", "Production secrets", status="Done", Notes=f"{ASKED}\n{TAP}")])
        out = self.filter("Built 1 card\nNeeds you:\n- add PROD_EC2_HOST, PROD_EC2_KEY for oplify-admin#71\n- pick a logo colour for the site\nDone.")
        self.assertIn("Needs you:\n- pick a logo colour for the site\nDone.", out)
        self.assertNotIn("PROD_EC2", out.split("Held by")[0])
        self.assertEqual(out.count("Held by your choice"), 1)

    def test_06e_a_label_with_text_does_not_hide_an_open_bullet(self):
        self.put_csv([row("T-4", "Production secrets", status="Done", Notes=f"{ASKED}\n{TAP}")])
        out = self.filter("Built 1 card\nNeeds you: 2 \u2014 both below\n- add PROD_EC2_HOST, PROD_EC2_KEY for oplify-admin#71\n- pick a logo colour for the site\nDone.")
        self.assertIn("- pick a logo colour for the site", out)
        self.assertIn("Needs you", out)
        self.assertNotIn("PROD_EC2", out.split("Held by")[0])
        out = self.filter("Needs you to:\n1. add PROD_EC2_HOST, PROD_EC2_KEY for oplify-admin#71\n2. pick a logo colour for the site")
        self.assertIn("2. pick a logo colour for the site", out)

    def test_06c_a_bare_label_with_only_answered_bullets_goes_too(self):
        self.put_csv([row("T-4", "Production secrets", status="Done", Notes=f"{ASKED}\n{TAP}")])
        out = self.filter("Built 1 card\nNeeds you:\n- add PROD_EC2_HOST, PROD_EC2_KEY for oplify-admin#71\nDone.")
        self.assertNotIn("Needs you", out)
        self.assertIn("Done.", out)

    def test_06d_the_held_line_has_no_quoted_question_prefix(self):
        self.put_csv([row("T-4", "Production secrets", status="Done", Notes=f"{ASKED}\n{TAP}")])
        out = self.filter(f"access: {ASK}")
        self.assertIn(": We will keep it on staging", out)
        self.assertNotIn(", asked", out)

    def test_07_needs_drops_a_blocked_row_whose_question_is_answered(self):
        blocker = "needs founder: " + ASK
        self.put_csv([row("T-4", "Production secrets", status="Done", Notes=f"{ASKED}\n{TAP}"),
                      row("T-5", "Promote", status="Blocked", Blocker=blocker, Class="access", Asked="2026-12-26T02:00Z", Notes="Promotion #71"),
                      row("T-6", "Other", status="Blocked", Blocker="needs founder: pick a logo colour for the site", Class="access", Asked="2026-12-26T02:00Z")],
                     header=ASK_HEADER)
        r = self.run_tracker("needs", "--all", "--json", "--project", "proj-a")
        self.assertEqual(r.returncode, 0, r.stderr)
        out = json.loads(r.stdout)
        self.assertEqual(len(out), 1, out)
        self.assertIn("T-6", out[0])
        txt = self.run_tracker("needs", "--all", "--project", "proj-a").stdout
        self.assertIn("held by your choice", txt)   # listed once, not dropped without a trace


if __name__ == "__main__":
    unittest.main()
