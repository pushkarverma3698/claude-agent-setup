#!/usr/bin/env python3
"""A new owner with no private overlay gets the whole routine workflow from this repo (T-161): python3 routines/ready/test_routine_skills_public.py
  - every skill the routine prompt (routine-new) and the routine and global skills tell an agent to load exists here with a SKILL.md
  - the example confs for the cross-repo routines name a prompt that exists, and their skills exist
  - none of the copied files carries a private name (the owner's projects, host, phone, UPI id, timezone)
No network, no tokens.
"""
import os
import re
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", ".."))

# What the issue names, plus what the cross-repo routines load. Each must be a folder with a SKILL.md in skills/ or routines/skills/.
REQUIRED = ["project-run", "project-task", "pr-adversary", "builder-preflight", "ship", "production-ready", "verify-after-deploy",
            "work-the-tracker", "orchestrate-builders", "systematic-debugging", "supervisor", "telegram-triage", "project-plan", "agent-audit"]
# Skills the harness ships itself: referenced by name, not installed from here.
BUILTIN = {"security-review", "code-review", "simplify", "init"}
PRIVATE = re.compile(r"oplify|bachelor|pushkar|founderos|turicks|kolkata|\bbh[-_]|@gmail|\+91|okaxis|\bIST\b|-100\d{8,}", re.I)
# Files this task copied or wrote. work-the-tracker and onboard-repo predate it and are outside this check.
COPIED_SKILLS = ["ship", "pr-adversary", "builder-preflight", "orchestrate-builders", "production-ready", "systematic-debugging", "verify-after-deploy"]
ROUTINE_SKILLS = ["project-run", "project-task", "project-plan", "supervisor", "telegram-triage", "agent-audit"]


def skill_dirs():
    out = {}
    for base in ("skills", "routines/skills"):
        d = os.path.join(ROOT, base)
        for n in sorted(os.listdir(d)):
            if os.path.isfile(os.path.join(d, n, "SKILL.md")):
                out[n] = os.path.join(d, n)
    return out


def files_under(rel):
    p = os.path.join(ROOT, rel)
    if os.path.isfile(p):
        return [p]
    return [os.path.join(r, f) for r, _, fs in os.walk(p) for f in sorted(fs) if "__pycache__" not in r and f != ".DS_Store" and not f.endswith(".pyc")]


def read(p):
    with open(p, encoding="utf-8") as fh:
        return fh.read()


class PublicRoutineSkills(unittest.TestCase):
    def test_required_skills_exist_with_a_skill_md(self):
        have = skill_dirs()
        for n in REQUIRED:
            self.assertIn(n, have, f"skill {n} has no SKILL.md in skills/ or routines/skills/")
            head = read(os.path.join(have[n], "SKILL.md")).split("\n", 4)
            self.assertEqual(head[0], "---", n)
            self.assertEqual(head[1], f"name: {n}", f"{n}: the frontmatter name must match the folder")
            self.assertTrue(head[2].startswith("description: "), n)

    def test_the_generated_routine_prompt_loads_a_skill_we_ship(self):
        src = read(os.path.join(ROOT, "routine-new"))
        m = re.search(r"Load the \\`([a-z][a-z0-9-]*)\\` skill \(Skill tool\)", src)
        self.assertIsNotNone(m, "routine-new no longer writes a prompt that loads a skill")
        self.assertIn(m.group(1), skill_dirs())

    def test_every_skill_a_skill_names_exists(self):
        have, refs = skill_dirs(), {}
        pats = [r"`([a-z][a-z0-9]*(?:-[a-z0-9]+)+|ship)` skill", r"[Ll]oad (?:the )?`([a-z][a-z0-9]*(?:-[a-z0-9]+)*)`",
                r"\bskill `([a-z][a-z0-9]*(?:-[a-z0-9]+)*)`", r"follows? the `([a-z][a-z0-9]*(?:-[a-z0-9]+)+)` skill"]
        for rel in ["skills"] + ["routines/skills"] + ["examples/claude-routines"]:
            for f in files_under(rel):
                if not f.endswith(".md"):
                    continue
                for p in pats:
                    for n in re.findall(p, read(f)):
                        refs.setdefault(n, os.path.relpath(f, ROOT))
        for n, f in sorted(refs.items()):
            if n in BUILTIN:
                continue
            self.assertIn(n, have, f"{f} tells an agent to load skill `{n}`, which is not in skills/ or routines/skills/")

    def test_example_confs_have_a_prompt_and_use_placeholders(self):
        d = os.path.join(ROOT, "examples", "claude-routines")
        for n in ("supervisor", "telegram-triage", "verify-after-deploy", "project-plan", "agent-audit"):
            conf, prompt = read(os.path.join(d, n + ".conf")), read(os.path.join(d, n + ".md"))
            self.assertRegex(conf, r"(?m)^REPO=your-repo-name\b", n)
            self.assertRegex(conf, r"(?m)^SCHEDULE=", n)
            self.assertIn(f"`{n}` skill", prompt, n)
            self.assertIn(n, skill_dirs(), n)

    def test_no_private_name_in_the_copied_files(self):
        paths = (["routines/skills/" + n for n in ROUTINE_SKILLS] + ["skills/" + n for n in COPIED_SKILLS]
                 + ["routines/jobs/definition-of-done.md", "docs/ROUTINES.md"]
                 + [f"examples/claude-routines/{n}.{e}" for n in ("supervisor", "telegram-triage", "verify-after-deploy", "project-plan", "agent-audit")
                    for e in ("conf", "md")])
        seen = 0
        for rel in paths:
            for f in files_under(rel):
                seen += 1
                for i, line in enumerate(read(f).splitlines(), 1):
                    self.assertIsNone(PRIVATE.search(line), f"{os.path.relpath(f, ROOT)}:{i} names something private: {line[:100]}")
        self.assertGreater(seen, 25)

    def test_skill_prose_says_owner_not_founder(self):
        # Tokens the tracker and scan.py parse keep the word: `--needs founder`, a "needs founder:" blocker, the "founder's ok" gate,
        # founder-actions.md, the FOUNDER sender label. Everything else in the Markdown skills names the role: the owner.
        kept = re.compile(r"--needs founder|needs founder|founder-actions|--founder-said|the founder's ok|FOUNDER")
        paths = ["routines/skills/" + n for n in ROUTINE_SKILLS] + ["skills/" + n for n in COPIED_SKILLS] + ["routines/jobs/definition-of-done.md"]
        for rel in paths:
            for f in (f for f in files_under(rel) if f.endswith(".md")):
                for i, line in enumerate(read(f).splitlines(), 1):
                    self.assertNotRegex(kept.sub("", line), r"(?i)\bfounders?\b", f"{os.path.relpath(f, ROOT)}:{i} says founder: {line[:100]}")

    def test_the_overlay_skill_list_is_not_a_fixed_list_in_install_laptop(self):
        self.assertNotIn("work-the-tracker onboard-repo", read(os.path.join(ROOT, "install-laptop")))


if __name__ == "__main__":
    unittest.main()
