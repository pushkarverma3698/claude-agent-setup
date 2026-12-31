#!/usr/bin/env python3
"""Tests for routines/bin/model-for and lib/routing.json. No network, no real models.
Usage: python3 routines/tests/test_model_for.py"""
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent.parent
MODEL_FOR = REPO / "routines" / "bin" / "model-for"
ROUTING_JSON = REPO / "lib" / "routing.json"


class ModelForTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.t = Path(self.tmp.name)

    def run_mf(self, *args, env=None, script=None):
        e = dict(os.environ)
        e.pop("MODEL_FOR_ROUTING", None)
        e.pop("MODEL_FOR_OUT_GROUPS", None)
        e.pop("AGENT_LIB_DIR", None)
        e.pop("MODEL_FOR_REPO", None)
        if env:
            e.update(env)
        cmd = ["python3", str(script or MODEL_FOR), *args]
        return subprocess.run(cmd, env=e, capture_output=True, text=True)

    def pick(self, *args, env=None, script=None):
        p = self.run_mf(*args, env=env, script=script)
        self.assertEqual(p.returncode, 0, f"stderr={p.stderr!r} stdout={p.stdout!r}")
        lines = p.stdout.splitlines()
        self.assertEqual(len(lines), 1, f"expected one JSON line, got: {p.stdout!r}")
        out = json.loads(lines[0])
        self.assertTrue(out.pop("step"))  # every answer names its step
        return out

    def assert_exit2_plain(self, p):
        self.assertEqual(p.returncode, 2, f"expected exit 2, got {p.returncode}: out={p.stdout!r} err={p.stderr!r}")
        self.assertEqual(p.stdout, "", f"expected empty stdout on exit 2, got {p.stdout!r}")
        err_lines = [l for l in p.stderr.splitlines() if l.strip()]
        self.assertEqual(len(err_lines), 1, f"expected one plain stderr line, got {p.stderr!r}")

    def test_fixed_opus_steps(self):
        for step in ("plan", "doc", "architecture", "debug", "daily-review"):
            with self.subTest(step=step):
                got = self.pick("--step", step, "--risk", "normal", "--size", "normal")
                self.assertEqual(got, {"harness": "claude", "model": "opus", "effort": "high", "next": None})

    def test_screens_and_sort_steps(self):
        self.assertEqual(
            self.pick("--step", "screens", "--risk", "small", "--size", "small"),
            {"harness": "claude", "model": "sonnet", "effort": "medium", "next": None},
        )
        self.assertEqual(
            self.pick("--step", "sort", "--risk", "small", "--size", "small"),
            {"harness": "agy", "model": "gemini-helium-low", "effort": None, "next": None},
        )

    def test_build_one_chain_for_every_size(self):
        for size in ("small", "normal", "large"):
            for risk in ("small", "normal"):
                with self.subTest(risk=risk, size=size):
                    base = ("--step", "build", "--risk", risk, "--size", size)
                    self.assertEqual(
                        self.pick(*base),
                        {"harness": "agy", "model": "gemini-helium-high", "effort": None, "next": "gemini-4-neon-high"},
                    )
                    self.assertEqual(
                        self.pick(*base, "--after", "gemini-helium-high"),
                        {"harness": "agy", "model": "gemini-4-neon-high", "effort": None, "next": "claude-sonnet-5-5-medium"},
                    )
                    self.assertEqual(
                        self.pick(*base, "--after", "gemini-4-neon-high")["model"], "claude-sonnet-5-5-medium")
                    self.assertEqual(
                        self.pick(*base, "--after", "claude-sonnet-5-5-medium"),
                        {"harness": "claude", "model": "sonnet", "effort": "medium", "next": "doc"},
                    )
                    self.assertEqual(
                        self.pick(*base, "--after", "sonnet"),
                        {"harness": "claude", "model": "opus", "effort": "high", "next": None},
                    )
                    self.assert_exit2_plain(self.run_mf(*base, "--after", "opus"))

    def test_only_a_named_repo_goes_to_google_also_as_a_fallback(self):
        own = {"MODEL_FOR_REPO": "pushkarverma3698/FounderOS"}
        base = ("--step", "build", "--risk", "normal", "--size", "normal")
        self.assertEqual(self.pick(*base, env=own)["harness"], "agy")
        for repo in ("client/their-app", "someone/founderos", "unknown"):   # the owner counts too
            env = {"MODEL_FOR_REPO": repo}
            with self.subTest(repo=repo):
                self.assertEqual(self.pick(*base, env=env), {"harness": "claude", "model": "sonnet", "effort": "medium", "next": "doc"})
                self.assert_exit2_plain(self.run_mf(*base, "--after", "opus", env=env))
                self.assert_exit2_plain(self.run_mf("--step", "sort", "--risk", "small", "--size", "small", env=env))   # only a Google model: refused
                for risk in ("small", "normal", "risky"):
                    for by in ("sonnet", "opus", "external"):
                        got = self.pick("--step", "review", "--risk", risk, "--size", "normal", "--built-by", by, env=env)
                        self.assertEqual(got["harness"], "claude", (risk, by))
                        self.assertNotIn("gemini", str(got["next"]))

    def test_a_missing_allow_list_is_broken_routing(self):
        data = json.loads(ROUTING_JSON.read_text())
        for bad in (None, {}, {"*": []}, {"a/b": ["agy"]}, {"*": "claude"}):
            data["harness_allowed"] = bad
            (self.t / "r.json").write_text(json.dumps(data))
            with self.subTest(bad=bad):
                self.assert_exit2_plain(self.run_mf("--step", "plan", "--risk", "normal", "--size", "normal", env={"MODEL_FOR_ROUTING": str(self.t / "r.json")}))

    def test_out_quota_group_is_skipped_for_builds_only(self):
        base = ("--step", "build", "--risk", "normal", "--size", "normal")
        env = {"MODEL_FOR_OUT_GROUPS": "gemini"}
        got = self.pick(*base, env=env)
        self.assertEqual((got["harness"], got["model"], got["next"]), ("agy", "claude-sonnet-5-5-medium", "sonnet"))
        # a build stopped on a model that is now out still finds what comes after it
        self.assertEqual(self.pick(*base, "--after", "gemini-helium-high", env=env)["model"], "claude-sonnet-5-5-medium")
        both = {"MODEL_FOR_OUT_GROUPS": "gemini,claude"}
        self.assertEqual(self.pick(*base, env=both)["harness"], "claude")
        # reviews use the reserve: never filtered
        review = self.pick("--step", "review", "--risk", "normal", "--size", "normal", env=both)
        self.assertEqual(review["model"], "claude-opus-5-5-high")

    def test_build_risky_any_size(self):
        for size in ("small", "normal", "large"):
            with self.subTest(size=size):
                base = ("--step", "build", "--risk", "risky", "--size", size)
                self.assertEqual(
                    self.pick(*base),
                    {"harness": "claude", "model": "sonnet", "effort": "medium", "next": "doc", "review": "opus"},
                )
                self.assertEqual(
                    self.pick(*base, "--after", "sonnet"),
                    {"harness": "claude", "model": "opus", "effort": "high", "next": None, "review": "opus"},
                )

    def test_risky_paths_escalate_risk(self):
        risky_samples = [
            "src/money/ledger.py",
            "app/billing/invoice.ts",
            "services/payment_gateway.go",
            "web/pages/login.tsx",
            "api/auth/jwt.py",
            "lib/session_store.rb",
            "db/schema.prisma",
            "db/migrations/004_init.sql",
            "core/tenant_scope.py",
            "scripts/deploy.sh",
            "hooks/token-guard.py",
            ".git/hooks/pre-commit",
            "examples/agent.sudoers",
            "config/secrets.yaml",
        ]
        for path in risky_samples:
            with self.subTest(path=path):
                got_build = self.pick("--step", "build", "--risk", "small", "--size", "small", "--paths", "README.md", path)
                self.assertEqual(got_build["model"], "sonnet")
                self.assertEqual(got_build["review"], "opus")
                got_rev = self.pick("--step", "review", "--risk", "small", "--size", "small", "--paths", path)
                self.assertEqual(got_rev, {"harness": "agy", "model": "claude-opus-5-5-high", "effort": None, "next": "opus"})

        # Non-risky path does not escalate; explicit --risk risky still wins over safe path
        safe = self.pick("--step", "build", "--risk", "small", "--size", "small", "--paths", "README.md", "docs/guide.md")
        self.assertEqual(safe["model"], "gemini-helium-high")
        still_risky = self.pick("--step", "build", "--risk", "risky", "--size", "small", "--paths", "README.md")
        self.assertEqual(still_risky["model"], "sonnet")
        self.assertEqual(still_risky["review"], "opus")

    def test_review_step_and_never_same_as_builder(self):
        # Reviews start on agy-opus (Claude on the Google account), so they leave the Gemini quota to builds
        agy_opus = {"harness": "agy", "model": "claude-opus-5-5-high", "effort": None, "next": "opus"}
        for risk in ("normal", "risky"):
            with self.subTest(default=risk):
                self.assertEqual(self.pick("--step", "review", "--risk", risk, "--size", "normal"), agy_opus)
        # T-304: built by any Gemini model -> a Claude model reviews, never another Gemini, at every risk and size and after a fallback
        for gem in ("gemini-helium-high", "gemini-4-neon-high", "gemini-4-neon-medium", "agy/gemini-4-neon-high", "gemini-4-hydrogen-high",
                    "agy/neon-high@vps", "agy/helium-high", "gemini-5-new", "gemini-4-neon-high,sonnet"):
            for risk in ("small", "normal", "risky"):
                for size in ("small", "normal", "large"):
                    with self.subTest(built_by=gem, risk=risk, size=size):
                        base = ("--step", "review", "--risk", risk, "--size", size, "--built-by", gem)
                        got = self.pick(*base)
                        self.assertEqual((got["harness"], got["model"]), ("agy", "claude-opus-5-5-high"))
                        self.assertNotIn("gemini", str(got["next"]))
                        self.assertNotIn("gemini", self.pick(*base, "--after", "claude-opus-5-5-high")["model"])
        for risk in ("normal", "risky"):
            self.assertEqual(self.pick("--step", "review", "--risk", risk, "--size", "normal", "--built-by", "sonnet"), agy_opus)
        # built by Opus -> no Opus reviewer on either tool
        alt = self.pick("--step", "review", "--risk", "risky", "--size", "normal", "--built-by", "opus")
        self.assertEqual((alt["harness"], alt["model"], alt["effort"]), ("claude", "sonnet", "high"))
        # out of quota on agy-opus -> the next Claude reviewer
        self.assertEqual(
            self.pick("--step", "review", "--risk", "normal", "--size", "normal", "--after", "claude-opus-5-5-high"),
            {"harness": "claude", "model": "opus", "effort": "high", "next": "sonnet"},
        )

    def test_claude_only_review_of_opus_work_is_sonnet_high(self):
        # T-257: a claude-only lane with an Opus builder used to exit 2; now sonnet at high effort reviews
        env = {"MODEL_FOR_HARNESS": "claude"}
        for risk in ("normal", "risky"):
            with self.subTest(risk=risk):
                out = self.pick("--step", "review", "--risk", risk, "--size", "normal", "--built-by", "claude/opus-5-5", env=env)
                self.assertEqual((out["harness"], out["model"], out["effort"]), ("claude", "sonnet", "high"))
        # a risky review never falls back to a Gemini model, with or without the claude-only switch
        for builder in ("opus", "claude/opus-5-5", "agy/claude-opus-5-5-high"):
            for e in (None, env):
                with self.subTest(builder=builder, env=e):
                    out = self.pick("--step", "review", "--risk", "risky", "--size", "normal", "--built-by", builder, env=e)
                    self.assertEqual(out["harness"], "claude")
                    self.assertNotIn("opus", out["model"])
        # never the builder's own family
        p = self.run_mf("--step", "review", "--risk", "risky", "--size", "normal", "--built-by", "sonnet-high", env=env)
        self.assertEqual(json.loads(p.stdout)["model"], "opus")
        # Gemini links are the last resort, after every Claude reviewer
        out = self.pick("--step", "review", "--risk", "normal", "--size", "normal", "--built-by", "opus", "--after", "gemini-4-neon-high")
        self.assertEqual((out["harness"], out["model"]), ("agy", "gemini-4-hydrogen-high"))
        # sonnet-built work never gets sonnet, whatever the chain position
        for risk in ("normal", "risky"):
            for e in (None, env):
                with self.subTest(sonnet_built=risk, env=e):
                    out = self.pick("--step", "review", "--risk", risk, "--size", "normal", "--built-by", "claude/sonnet-5-5", env=e)
                    self.assertNotEqual(out["model"], "sonnet")
                    p = self.run_mf("--step", "review", "--risk", risk, "--size", "normal", "--built-by", "claude/sonnet-5-5", "--after", "opus", env=e)
                    self.assertNotIn('"sonnet"', p.stdout)
        # sonnet-built normal work on a claude-only lane is reviewed by opus, as before
        out = self.pick("--step", "review", "--risk", "normal", "--size", "normal", "--built-by", "sonnet", env=env)
        self.assertEqual(out["model"], "opus")
        # no Claude reviewer at all (opus and sonnet both built it) still exits 2, never a Gemini model
        self.assert_exit2_plain(self.run_mf("--step", "review", "--risk", "normal", "--size", "normal", "--built-by", "opus",
                                            env={"MODEL_FOR_HARNESS": "agy-none"}))

    def test_several_builders_are_all_excluded_along_the_whole_chain(self):
        base = ("--step", "review", "--risk", "normal", "--size", "small")
        two = base + ("--built-by", "agy/gemini-4-neon-high@vps,claude/opus-5-5@vps")
        got = self.pick(*two)
        self.assertEqual((got["model"], got["next"]), ("sonnet", None))  # never opus, a builder's, nor a Gemini model
        risky = self.pick("--step", "review", "--risk", "risky", "--size", "small", "--built-by", "gemini-4-neon-high,opus")
        self.assertEqual((risky["model"], risky["next"]), ("sonnet", None))
        self.assert_exit2_plain(self.run_mf(*base, "--built-by", "claude/sonnet-5-5,claude/opus-5-5", env={"MODEL_FOR_HARNESS": "claude"}))

    def test_unknown_inputs_exit_2_plain_line(self):
        bad_cases = [
            ("--step", "bogus", "--risk", "normal", "--size", "normal"),
            ("--step", "build", "--risk", "extreme", "--size", "normal"),
            ("--step", "build", "--risk", "normal", "--size", "huge"),
            ("--step", "build", "--risk", "normal", "--size", "normal", "--after", "no-such-model"),
            ("--step", "plan", "--risk", "normal", "--size", "normal", "--after", "opus"),
            ("--step", "build"),
        ]
        for args in bad_cases:
            with self.subTest(args=args):
                self.assert_exit2_plain(self.run_mf(*args))

    def test_broken_routing_json_exits_2_never_defaults(self):
        missing = self.t / "does-not-exist.json"
        self.assert_exit2_plain(
            self.run_mf("--step", "plan", "--risk", "normal", "--size", "normal", env={"MODEL_FOR_ROUTING": str(missing)})
        )
        bad_json = self.t / "bad.json"
        bad_json.write_text("{not valid json")
        self.assert_exit2_plain(
            self.run_mf("--step", "plan", "--risk", "normal", "--size", "normal", env={"MODEL_FOR_ROUTING": str(bad_json)})
        )
        bad_schema = self.t / "bad_schema.json"
        bad_schema.write_text(json.dumps({"models": {}, "steps": {}}))
        self.assert_exit2_plain(
            self.run_mf("--step", "plan", "--risk", "normal", "--size", "normal", env={"MODEL_FOR_ROUTING": str(bad_schema)})
        )
        bad_regex = self.t / "bad_regex.json"
        data = json.loads(ROUTING_JSON.read_text())
        data["risky_paths"] = ["[unclosed"]
        bad_regex.write_text(json.dumps(data))
        self.assert_exit2_plain(
            self.run_mf("--step", "plan", "--risk", "normal", "--size", "normal", env={"MODEL_FOR_ROUTING": str(bad_regex)})
        )

    def test_one_line_model_change_in_routing_json(self):
        raw = ROUTING_JSON.read_text()
        self.assertEqual(raw.count('"gemini-helium-high"'), 1, "each model id should appear once in routing.json")
        changed = self.t / "routing.json"
        changed.write_text(raw.replace('"gemini-helium-high"', '"gemini-helium-v2-high"'))
        got = self.pick("--step", "build", "--risk", "small", "--size", "small", env={"MODEL_FOR_ROUTING": str(changed)})
        self.assertEqual(got["model"], "gemini-helium-v2-high")

    OAI = {"harness": "oai", "model": "ds-coder", "effort": None, "family": "dscoder", "endpoint": "https://api.example.com/v1", "key_env": "EXAMPLE_OAI_KEY"}
    EXPLORE = "pushkarverma3698/claude-agent-setup"

    def oai_routing(self, **spec):
        data = json.loads(ROUTING_JSON.read_text())
        data["models"]["oai-x"] = {**self.OAI, **spec}
        data["explore_projects"] = [self.EXPLORE]
        data["steps"]["build"]["chain"] = ["oai-x", *data["steps"]["build"]["chain"]]
        data["harness_allowed"][self.EXPLORE] = ["agy", "claude", "oai"]
        path = self.t / "oai-routing.json"
        path.write_text(json.dumps(data))
        return {"MODEL_FOR_ROUTING": str(path)}

    def pick_build(self, env, repo=EXPLORE):
        return self.pick("--step", "build", "--risk", "small", "--size", "small", env={**env, **({"MODEL_FOR_REPO": repo} if repo else {})})

    def test_oai_model_is_skipped_unless_enabled_true(self):
        for spec in ({"enabled": False}, {}, {"enabled": "yes"}):
            with self.subTest(spec=spec):
                if "enabled" in spec and not isinstance(spec["enabled"], bool):
                    self.assertEqual(self.run_mf("--step", "build", "--risk", "small", "--size", "small", env=self.oai_routing(**spec)).returncode, 2)
                    continue
                self.assertEqual(self.pick_build(self.oai_routing(**spec))["harness"], "agy")

    def test_enabled_oai_model_is_picked_only_for_an_explore_project_and_names_its_endpoint_and_key_variable(self):
        env = self.oai_routing(enabled=True)
        got = self.pick_build(env)
        self.assertEqual((got["harness"], got["model"], got["endpoint"], got["key_env"]),
                         ("oai", "ds-coder", "https://api.example.com/v1", "EXAMPLE_OAI_KEY"))
        self.assertEqual(self.pick_build(env, repo="pushkarverma3698/oplify-api")["harness"], "claude")
        self.assertEqual(self.pick_build(env, repo=None)["harness"], "agy")  # no project named: never oai

    def test_oai_entry_needs_an_https_endpoint_and_a_plain_key_variable_name(self):
        for bad in ({"endpoint": "http://api.example.com"}, {"endpoint": None}, {"key_env": "has space"}, {"key_env": "NOSUFFIX"}, {"key_env": None}):
            with self.subTest(bad=bad):
                p = self.run_mf("--step", "build", "--risk", "small", "--size", "small", env=self.oai_routing(enabled=False, **bad))
                self.assertEqual(p.returncode, 2, p.stdout)

    def test_the_shipped_routing_has_an_oai_example_that_is_off(self):
        spec = json.loads(ROUTING_JSON.read_text())["models"]["oai-example"]
        self.assertEqual((spec["harness"], spec["enabled"]), ("oai", False))
        got = self.pick("--step", "build", "--risk", "small", "--size", "small", env={"MODEL_FOR_REPO": self.EXPLORE})
        self.assertNotEqual(got["harness"], "oai")

    def test_finds_lib_when_installed(self):
        bin_dir = self.t / "usr" / "local" / "bin"
        lib_dir = self.t / "usr" / "local" / "lib" / "claude-routines"
        bin_dir.mkdir(parents=True)
        lib_dir.mkdir(parents=True)
        installed_bin = bin_dir / "model-for"
        shutil.copy2(MODEL_FOR, installed_bin)
        shutil.copy2(ROUTING_JSON, lib_dir / "routing.json")
        got = self.pick("--step", "sort", "--risk", "small", "--size", "small", script=installed_bin)
        self.assertEqual(got, {"harness": "agy", "model": "gemini-helium-low", "effort": None, "next": None})


if __name__ == "__main__":
    unittest.main()
