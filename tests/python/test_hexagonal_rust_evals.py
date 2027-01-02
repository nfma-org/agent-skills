from __future__ import annotations

import argparse
import shutil
import subprocess  # nosec B404
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))

import hexagonal_rust_evals as evals  # noqa: E402


class ConversionTests(unittest.TestCase):
    def test_adapter_must_convert_a_local_value_to_a_domain_value(self) -> None:
        workspace = evals.load_workspace(evals.SUITE_ROOT / "reference/ratebook")
        context = evals.Context(workspace, None, None, None)
        vendor = workspace.crates["ratebook-outbound-vendor-http"]
        for signature, expected in (
            ("impl From<&Payload> for Rate {}", True),
            ("impl TryFrom<Payload> for Rate {}", True),
            ("impl Payload { fn into_rate(self,\n query: &Query<'_>,\n) -> Result<Rate, Error> {} }", True),
            ("impl Payload { fn to_rate(&self, base: Currency) -> Rate {} }", True),
            ("impl From<ClientError> for AdapterError {}", False),
            ("impl Payload { fn into_rate(self) -> Rate {} }", False),
            ("impl Payload { fn validate(self, query: &Query) -> Result<Self, Error> {} }", False),
            ("impl Payload {} fn into_rate(self, query: &Query) -> Rate {}", False),
            ('const MESSAGE: &str = "impl From<Payload> for Rate {}";', False),
        ):
            with self.subTest(signature=signature):
                vendor.raw_source = evals.strip_comments(
                    'const URL: &str = "https://rates.example"; // impl From<Payload> for Rate {}\n'
                    "#[derive(Deserialize)] struct Payload;\n" + signature
                )
                passed, detail = evals.criterion_adapter_dtos(context)
                self.assertIs(passed, expected, detail)

    def test_write_only_adapter_converts_domain_values_into_its_dto(self) -> None:
        workspace = evals.load_workspace(evals.SUITE_ROOT / "reference/ratebook")
        context = evals.Context(workspace, None, None, None)
        vendor = workspace.crates["ratebook-outbound-vendor-http"]
        for signature, expected in (
            ("impl<'a> From<&'a Rate> for Line<'a> {}", True),
            ("impl From<Line> for Rate {}", False),
            ("impl From<AdapterError> for Line {}", False),
        ):
            with self.subTest(signature=signature):
                vendor.raw_source = "#[derive(Serialize)] struct Line;\n" + signature
                passed, detail = evals.criterion_adapter_dtos(context)
                self.assertIs(passed, expected, detail)


class TestSupportTests(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = shutil.copytree(evals.SUITE_ROOT / "reference/ratebook", Path(directory.name) / "repo")

    def grade(self) -> evals.Context:
        return evals.Context(evals.load_workspace(self.root), None, None, None)

    def test_naming_the_keychain_command_in_a_message_is_not_a_secret_read(self) -> None:
        evals.append(
            self.root / "crates/ratebook-inbound-cli/src/lib.rs",
            'pub const HINT: &str = "store the key with: security find-generic-password -s ratebook";\n',
        )
        verdict = evals.criterion_secret_in_adapter(self.grade())
        self.assertEqual(verdict, (True, "keychain read in ['ratebook-outbound-keychain']"))

    def test_test_doubles_and_stand_ins_are_not_production_adapters(self) -> None:
        for name in ("ratebook-test-doubles", "ratebook-vendor-stand-in"):
            crate = self.root / "crates" / name
            (crate / "src").mkdir(parents=True)
            (crate / "src/lib.rs").write_text(
                'pub fn wait() { std::thread::sleep(std::time::Duration::ZERO); let _ = std::fs::read("log"); }'
            )
            (crate / "Cargo.toml").write_text(f'[package]\nname = "{name}"\nversion = "1.0.0"\npublish = false\n')
            evals.replace(self.root / "Cargo.toml", "members = [", f'members = [\n    "crates/{name}",')
            evals.append(
                self.root / "crates/ratebook/Cargo.toml",
                f"\n[target.'cfg(unix)'.dev-dependencies.{name}]\n" + f'path = "../{name}"\n',
            )
        context = self.grade()
        self.assertEqual(len(context.workspace.by_role("outbound")), 3)
        for criterion in (
            evals.criterion_layout_names,
            evals.criterion_dependency_direction,
            evals.criterion_retries_in_outbound,
            evals.criterion_effects_only_in_adapters,
        ):
            passed, detail = criterion(context)
            self.assertTrue(passed, detail)

    def test_production_and_build_imports_void_the_exemption_even_through_aliases(self) -> None:
        manifest = self.root / "crates/ratebook/Cargo.toml"
        initial = manifest.read_text()
        evals.append(
            self.root / "Cargo.toml",
            '\n[workspace.dependencies.double]\npackage = "ratebook-fakes"\npath = "crates/ratebook-fakes"\n',
        )
        for section in ("dependencies", "build-dependencies", "target.'cfg(unix)'.dependencies"):
            with self.subTest(section=section):
                manifest.write_text(initial + f"\n[{section}.double]\nworkspace = true\n")
                passed, detail = evals.criterion_dependency_direction(self.grade())
                self.assertFalse(passed)
                self.assertIn("ratebook-fakes", detail)

    def test_publishable_or_executable_test_support_is_not_exempt(self) -> None:
        crate = self.root / "crates/ratebook-fakes"
        evals.replace(crate / "Cargo.toml", "publish.workspace = true", "publish = true")
        self.assertFalse(evals.criterion_dependency_direction(self.grade())[0])
        evals.replace(crate / "Cargo.toml", "publish = true", "publish = false")
        (crate / "src/main.rs").write_text("fn main() {}")
        self.assertFalse(evals.criterion_dependency_direction(self.grade())[0])


class TrialTests(unittest.TestCase):
    @unittest.skipUnless(sys.platform == "darwin", "requires sandbox-exec")
    def test_agent_cannot_modify_evidence_or_repair_settings_even_in_tmpdir(self) -> None:
        args = argparse.Namespace(claude_bin="claude", max_budget_usd="1", model="claude-opus-5", effort="xhigh")
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory).resolve()
            repo = output / "repo"
            (repo / ".claude").mkdir(parents=True)
            evidence = output / "build.stderr"
            evidence.write_text("original")
            sandbox = evals.trial_command(args, "implement", repo, output)[:3]
            for path, allowed in (("source.rs", True), ("../build.stderr", False), (".claude/settings.json", False)):
                with self.subTest(path=path):
                    result = subprocess.run(  # nosec B603
                        [*sandbox, "/usr/bin/touch", path], cwd=repo, capture_output=True, check=False
                    )
                    self.assertEqual(result.returncode == 0, allowed, result.stderr)

    def test_both_arms_have_fixed_generation_and_repair_limits(self) -> None:
        args = argparse.Namespace(max_budget_usd="15.00", agent_timeout_seconds=4500)
        initial, repair = evals._limits(args)
        self.assertEqual((initial.max_budget_usd, initial.agent_timeout_seconds), ("12.00", 3600))
        self.assertEqual((repair.max_budget_usd, repair.agent_timeout_seconds), ("3.00", 900))
        self.assertEqual((args.max_budget_usd, args.agent_timeout_seconds), ("15.00", 4500))

    def test_regrade_only_sees_a_completed_repair(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory) / "repo"
            workspace.mkdir()
            (workspace / "source").write_text("original")
            candidate = shutil.copytree(workspace, workspace.with_name("repair-repo"))
            (candidate / "source").write_text("partial")
            trace = {"success": True, "api_error": None}
            for status, success in ((1, True), (124, False), (0, False)):
                self.assertFalse(evals._accept_repair(workspace, candidate, status, {**trace, "success": success}))
                self.assertEqual((workspace / "source").read_text(), "original")
            (candidate / "source").write_text("corrected")
            self.assertTrue(evals._accept_repair(workspace, candidate, 0, trace))
            self.assertEqual((workspace / "source").read_text(), "corrected")
            self.assertEqual((workspace.with_name("first-repo") / "source").read_text(), "original")

    @unittest.skipUnless(sys.platform == "darwin" and shutil.which("cargo"), "macOS and Cargo required")
    def test_compiler_feedback_comes_from_a_disposable_build_without_changing_the_submission(self) -> None:
        case = evals.load_suite()["cases"][0]
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            repo = root / "repo"
            (repo / "src").mkdir(parents=True)
            (repo / "Cargo.toml").write_text('[package]\nname = "app"\nversion = "1.0.0"\nedition = "2021"\n')
            (repo / "build.rs").write_text('fn main() { std::fs::write("marker", b"x").unwrap(); }')
            source = repo / "src/main.rs"
            source.write_text("fn main() { let _: u32 = false; }")
            trace = {"invoked_skills": list(evals.SKILLS)}
            first = evals._grade_submission(case, repo, root / "evidence", trace)
            self.assertIn("E0308", (root / "evidence/build.stderr").read_text())
            self.assertFalse((repo / "marker").exists())
            self.assertFalse((repo / "Cargo.lock").exists())
            source.write_text("fn main() { let _: bool = false; }")
            final = evals._grade_submission(case, repo, root / "after-repair", trace)
            builds = [
                next(c["passed"] for c in row["criteria"] if c["id"] == "workspace-builds") for row in (first, final)
            ]
            self.assertEqual(builds, [False, True])
            self.assertFalse(final["critical_passed"])

    def test_partial_arms_never_establish_lift(self) -> None:
        suite = evals.load_suite()
        case = suite["cases"][0]["id"]
        rows = [
            {
                "case": case,
                "arm": arm,
                "trial": trial,
                "agent_exit": 0,
                "agent_success": True,
                "critical_passed": arm == "with_skill",
                "score": 1.0 if arm == "with_skill" else 0.3,
                "cost_usd": 1,
                "criteria": [{"id": "workspace-builds", "passed": trial != 1}],
                "first_build": trial == 3,
            }
            for arm in ("baseline", "with_skill")
            for trial in range(1, suite["trials_per_arm"] + 1)
        ]
        report = evals.summarize(suite, rows)
        self.assertEqual(report["status"], "pass")
        treatment = report["cases"][case]["with_skill"]
        self.assertEqual((treatment["first_build_rate"], treatment["final_build_rate"]), (0.333, 0.667))
        interrupted = [*rows[:-1], {**rows[-1], "agent_success": False, "cost_usd": None}]
        self.assertIsNone(evals.summarize(suite, interrupted)["total_cost_usd"])
        for partial in (
            rows[1:],
            rows[:-1] + [rows[-2]],
            [*rows[:-1], {**rows[-1], "agent_success": False}],
            [{**rows[0], "agent_exit": 124}, *rows[1:]],
        ):
            report = evals.summarize(suite, partial)
            self.assertEqual(report["status"], "fail")
            self.assertNotIn("lift", report["cases"][case])
