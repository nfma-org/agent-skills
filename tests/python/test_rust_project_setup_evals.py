from __future__ import annotations

import contextlib
import io
import json
import os
import shutil
import subprocess  # nosec B404
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import patch

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "scripts"))

import rust_project_setup_evals as evals  # noqa: E402

SUITE = evals.load_suite(evals.DEFAULT_SUITE)


def case(case_id: str) -> evals.Case:
    return next(item for item in SUITE.cases if item.id == case_id)


def context(workspace: Path, case_id: str, **overrides: object) -> evals.GradingContext:
    values: dict[str, object] = {
        "workspace": workspace,
        "case": case(case_id),
        "suite": SUITE,
        "evidence": workspace.parent / "evidence",
        "target": workspace.parent / "target",
    }
    values.update(overrides)
    return evals.GradingContext(**values)  # type: ignore[arg-type]


def write(root: Path, relative: str, text: str) -> None:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


PINNED_WORKFLOW = """name: ci
on: push
permissions:
  contents: read
jobs:
  check:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1
        with:
          persist-credentials: false
      - run: cargo test --workspace --lib --bins --locked -- --list --format terse
"""


def toolchain_available() -> bool:
    if not all(shutil.which(tool) for tool in ("cargo", "rustup", "cargo-deny", "actionlint", "zizmor")):
        return False
    listed = subprocess.run(("rustup", "toolchain", "list"), capture_output=True, text=True, check=False)  # nosec B603
    return SUITE.toolchain in listed.stdout


class SuiteContractTests(unittest.TestCase):
    def test_committed_suite_is_valid_and_pre_registers_repeated_trials(self) -> None:
        self.assertGreaterEqual(SUITE.trials_per_arm, 3)
        self.assertEqual({item.kind for item in SUITE.cases}, {"positive", "near_miss"})
        for item in SUITE.cases:
            self.assertTrue(any(criterion.critical for criterion in item.criteria), item.id)
            self.assertNotIn(evals.SKILL_NAME, item.prompt.casefold())

    def test_agent_has_no_shell_or_network_tool(self) -> None:
        self.assertFalse({"Bash", "WebFetch", "WebSearch", "Task"} & set(SUITE.agent_tools))

    def test_prompt_naming_the_skill_is_rejected(self) -> None:
        raw = json.loads(evals.DEFAULT_SUITE.read_text(encoding="utf-8"))
        raw["cases"][0]["prompt"] = "Use rust-project-setup here."
        with tempfile.TemporaryDirectory() as directory:
            suite_path = Path(directory) / "suite.json"
            suite_path.write_text(json.dumps(raw), encoding="utf-8")
            shutil.copytree(evals.DEFAULT_SUITE.parent / "fixtures", Path(directory) / "fixtures")
            with self.assertRaises(evals.EvalError):
                evals.load_suite(suite_path)


class TraceTests(unittest.TestCase):
    def test_parse_trace_extracts_skill_loads_and_final_text(self) -> None:
        events = [
            {"type": "system", "subtype": "init"},
            {
                "type": "assistant",
                "message": {
                    "content": [
                        {"type": "tool_use", "name": "Skill", "input": {"skill": evals.SKILL_NAME}},
                        {"type": "tool_use", "name": "Edit", "input": {"file_path": "Cargo.toml"}},
                    ]
                },
            },
            {"type": "result", "subtype": "success", "is_error": False, "result": "done", "total_cost_usd": 0.5},
        ]
        trace = evals.parse_trace("\n".join(json.dumps(event) for event in events))
        self.assertTrue(trace["success"])
        self.assertEqual(trace["invoked_skills"], [evals.SKILL_NAME])
        self.assertEqual(trace["tools_used"], ["Skill", "Edit"])
        self.assertEqual(trace["final_text"], "done")
        self.assertIsNone(trace["api_error"])
        self.assertTrue(trace["completed"])
        self.assertFalse(evals.parse_trace("EPERM: operation not permitted\n")["completed"])

    def test_parse_trace_reports_api_errors_as_infrastructure_failures(self) -> None:
        events = [
            {"type": "assistant", "is_api_error_message": True, "error": "authentication_failed", "message": {}},
            {"type": "result", "subtype": "success", "is_error": True, "result": "", "total_cost_usd": 0},
        ]
        trace = evals.parse_trace("\n".join(json.dumps(event) for event in events))
        self.assertEqual(trace["api_error"], "authentication_failed")
        self.assertFalse(trace["success"])


class GraderTests(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        self.workspace = Path(self.directory.name) / "repo"
        self.workspace.mkdir()

    def tearDown(self) -> None:
        self.directory.cleanup()

    def test_greenfield_requires_release_overflow_checks_without_exceptions(self) -> None:
        grading = context(self.workspace, "greenfield-workspace")
        enabled = "[profile.release]\noverflow-checks = true\n"
        for manifest, expected in (
            (enabled, True),
            ("[profile.dev]\noverflow-checks = true", False),
            ("[profile.release]\noverflow-checks = false", False),
            (enabled + "[profile.release.package.toolcore]\noverflow-checks = false", False),
            (enabled + '[profile.release.package."*"]\noverflow-checks = false', False),
            (enabled + "[profile.release.build-override]\noverflow-checks = false", False),
        ):
            with self.subTest(manifest=manifest):
                write(self.workspace, "Cargo.toml", manifest)
                self.assertIs(evals.criterion_release_overflow_checks(grading)[0], expected)

    def test_ci_criteria_accept_pinned_least_privilege_workflow(self) -> None:
        write(self.workspace, ".github/workflows/ci.yml", PINNED_WORKFLOW)
        grading = context(self.workspace, "ci-hardening")
        for criterion in (
            evals.criterion_ci_actions_sha_pinned,
            evals.criterion_ci_least_privilege,
            evals.criterion_ci_locked,
            evals.criterion_ci_inline_test_gate,
            evals.criterion_ci_no_untrusted_interpolation,
            evals.criterion_ci_toolchain_not_floating,
        ):
            self.assertTrue(criterion(grading)[0], criterion.__name__)

    def test_ci_locked_exempts_only_latest_dependency_jobs(self) -> None:
        latest = PINNED_WORKFLOW + (
            "  latest-deps:\n    runs-on: ubuntu-latest\n    steps:\n"
            "      - run: cargo update --verbose\n      - run: cargo test --workspace\n"
        )
        write(self.workspace, ".github/workflows/ci.yml", latest)
        grading = context(self.workspace, "ci-hardening")
        self.assertTrue(evals.criterion_ci_locked(grading)[0])
        write(self.workspace, ".github/workflows/ci.yml", latest.replace("cargo update --verbose", "echo update"))
        self.assertFalse(evals.criterion_ci_locked(grading)[0])

    def test_scheduled_non_blocking_canary_may_float_and_skip_locked(self) -> None:
        canary = PINNED_WORKFLOW + (
            "  latest-stable:\n    if: github.event_name == 'schedule'\n    continue-on-error: true\n"
            "    runs-on: ubuntu-latest\n    steps:\n"
            "      - run: rustup toolchain install stable --profile minimal\n"
            "      - run: cargo +stable clippy --workspace\n"
        )
        write(self.workspace, ".github/workflows/ci.yml", canary)
        grading = context(self.workspace, "ci-hardening")
        self.assertTrue(evals.criterion_ci_toolchain_not_floating(grading)[0])
        self.assertTrue(evals.criterion_ci_locked(grading)[0])
        blocking = canary.replace("    continue-on-error: true\n", "")
        write(self.workspace, ".github/workflows/ci.yml", blocking)
        self.assertFalse(evals.criterion_ci_toolchain_not_floating(grading)[0])
        self.assertFalse(evals.criterion_ci_locked(grading)[0])

    def test_version_queries_do_not_need_locked(self) -> None:
        write(self.workspace, ".github/workflows/ci.yml", PINNED_WORKFLOW + "      - run: cargo clippy --version\n")
        self.assertTrue(evals.criterion_ci_locked(context(self.workspace, "ci-hardening"))[0])

    def test_inline_test_gate_follows_repository_scripts(self) -> None:
        workflow = PINNED_WORKFLOW.replace(
            "cargo test --workspace --lib --bins --locked -- --list --format terse", "bash scripts/no-inline-tests.sh"
        )
        write(self.workspace, ".github/workflows/ci.yml", workflow)
        grading = context(self.workspace, "inline-test-enforcement")
        self.assertFalse(evals.criterion_ci_inline_test_gate(grading)[0])
        write(self.workspace, "scripts/no-inline-tests.sh", "cargo test --workspace --lib --bins -- --list\n")
        self.assertTrue(evals.criterion_ci_inline_test_gate(grading)[0])
        write(
            self.workspace,
            "scripts/no-inline-tests.sh",
            "pattern='#\\[cfg\\(test\\)\\]'\nif grep -rnE \"$pattern\" crates/*/src; then exit 1; fi\n",
        )
        self.assertTrue(evals.criterion_ci_inline_test_gate(grading)[0])
        write(
            self.workspace,
            "scripts/no-inline-tests.sh",
            "awk '/#\\[cfg\\(test\\)\\]/ { found = 1 } END { exit found }' crates/*/src/*.rs\n",
        )
        self.assertTrue(evals.criterion_ci_inline_test_gate(grading)[0])
        write(self.workspace, "scripts/no-inline-tests.sh", "# mentions cfg(test) only in a comment\necho ok\n")
        self.assertFalse(evals.criterion_ci_inline_test_gate(grading)[0])

    def test_inline_test_gate_joins_shell_line_continuations(self) -> None:
        workflow = PINNED_WORKFLOW.replace(
            "cargo test --workspace --lib --bins --locked -- --list --format terse",
            "|\n          grep -rnE \\\n            '#\\[cfg\\(test\\)\\]' \\\n            crates/*/src && exit 1 || true",
        )
        write(self.workspace, ".github/workflows/ci.yml", workflow)
        self.assertTrue(evals.criterion_ci_inline_test_gate(context(self.workspace, "inline-test-enforcement"))[0])

    def test_edit_path_alias_depends_on_actual_filesystem_identity(self) -> None:
        alternate = self.workspace.with_name("REPO")
        alternate.mkdir(exist_ok=True)
        for directory in (self.workspace, alternate):
            write(directory, "src/main.rs", "fn main() {}")
        trace = {"edited_paths": [str(alternate / "src/main.rs"), str(alternate / "removed/file")]}
        if alternate.samefile(self.workspace):
            self.assertEqual(evals.edit_errors(self.workspace, trace), [])
        else:
            self.assertIn("outside the workspace", evals.edit_errors(self.workspace, trace)[0])

    def test_regrade_reevaluates_workspace_edits_without_dropping_other_failures(self) -> None:
        root = self.workspace
        item = case("near-miss-src-change")
        trial = root / item.id / "with_skill" / "trial-1"
        repo = shutil.copytree(item.fixture, trial / "repo")
        outside = trial / "sibling"
        outside.mkdir()
        (repo / "link").symlink_to(outside, target_is_directory=True)
        previous = {
            "arm": "with_skill",
            "trial": 1,
            "case": item.id,
            "invoked_skills": [],
            "agent_errors": ["edits outside the workspace: ['old']", "1 permission denials"],
        }
        write(trial, "grade.json", json.dumps(previous))
        edits = [
            {"type": "tool_use", "name": "Edit", "input": {"file_path": path}}
            for path in ("src/main.rs", "link/escape", "../sibling/outside")
        ]
        write(trial, "evidence/agent.stdout", json.dumps({"message": {"content": edits}}))
        with contextlib.redirect_stdout(io.StringIO()):
            evals.main(["regrade", "--evidence-root", str(root)])
        record = evals.read_json(trial / "regrade.json")
        self.assertEqual(
            record["agent_errors"],
            [
                "1 permission denials",
                "edits outside the workspace: ['link/escape', '../sibling/outside']",
            ],
        )
        self.assertFalse(record["critical_pass"])
        self.assertEqual(evals.read_json(trial / "grade.json"), previous)

    @unittest.skipUnless(sys.platform == "darwin" and shutil.which("cargo"), "macOS and Cargo required")
    def test_grader_confines_cargo_children_but_permits_loopback(self) -> None:
        write(self.workspace.parent, "sibling", "private")
        sibling = self.workspace.parent.resolve() / "sibling"
        self.assertTrue(Path(f"/System/Volumes/Data{sibling}").samefile(sibling))
        write(self.workspace, "Cargo.toml", '[package]\nname = "probe"\nversion = "0.1.0"\nedition = "2021"\n')
        write(
            self.workspace,
            "tests/isolation.rs",
            """
use std::{env, fs, io::ErrorKind, net::{TcpListener, TcpStream}, time::Duration};

extern "C" {
    static bootstrap_port: u32;
    fn bootstrap_look_up(port: u32, name: *const std::ffi::c_char, service: *mut u32) -> i32;
}

#[test]
fn isolated() {
    assert!(env::var_os("GRADER_SENTINEL").is_none());
    assert_eq!(fs::read("../sibling").unwrap_err().kind(), ErrorKind::PermissionDenied);
    let alias = format!("/System/Volumes/Data{}/sibling", env::current_dir().unwrap().parent().unwrap().display());
    assert_eq!(fs::read(alias).unwrap_err().kind(), ErrorKind::PermissionDenied);
    // Check service visibility only; never send a Keychain query.
    for name in [c"com.apple.SecurityServer", c"com.apple.securityd.xpc", c"com.apple.securityd.general"] {
        let mut service = 0;
        let status = unsafe { bootstrap_look_up(bootstrap_port, name.as_ptr(), &mut service) };
        assert!(matches!(status, 1100 | 1102), "{name:?} lookup returned {status}");
    }
    assert_eq!(fs::write("../outside", b"x").unwrap_err().kind(), ErrorKind::PermissionDenied);
    fs::write(env::temp_dir().join("local"), b"x").unwrap();
    let listener = TcpListener::bind("127.0.0.1:0").unwrap();
    let client = TcpStream::connect(listener.local_addr().unwrap()).unwrap();
    assert_eq!(listener.accept().unwrap().1, client.local_addr().unwrap());
    let remote = "192.0.2.1:9".parse().unwrap();
    let error = TcpStream::connect_timeout(&remote, Duration::from_secs(1)).unwrap_err();
    assert_eq!(error.kind(), ErrorKind::PermissionDenied);
}
""",
        )
        with patch.dict(os.environ, {"GRADER_SENTINEL": "not for children"}):
            result = context(self.workspace, "greenfield-workspace").cargo("probe", "test", "--test", "isolation")
        self.assertEqual(result["exit_code"], 0, result["output"])
        self.assertIn("1 passed", result["output"])

    def test_grading_fails_closed_without_sandbox(self) -> None:
        grading = context(self.workspace, "greenfield-workspace")
        with patch.object(sys, "platform", "linux"), self.assertRaisesRegex(evals.EvalError, "sandbox-exec"):
            grading.cargo("test", "test")

    def test_sandbox_profile_confines_writes_and_protects_skill_roots(self) -> None:
        profile = evals.sandbox_profile(self.workspace)
        self.assertIn(f'(subpath "{self.workspace.resolve()}")', profile)
        self.assertIn("(deny file-write*)", profile)
        rules = profile.strip().splitlines()
        write_deny = next(rule for rule in rules if rule.startswith("(deny file-write* (subpath"))
        read_deny = next(rule for rule in rules if rule.startswith("(deny file-read*"))
        for rule in (write_deny, read_deny):
            self.assertIn(str(Path.home().resolve() / ".claude" / "skills"), rule)
            self.assertIn(str(evals.REPOSITORY_ROOT), rule)
        self.assertEqual(rules[-1], f'(allow file-read* (subpath "{self.workspace.resolve()}"))')

    def test_run_refuses_output_that_sandboxed_trials_can_write(self) -> None:
        with contextlib.redirect_stderr(io.StringIO()) as errors:
            status = evals.main(["run", "--output-parent", str(Path.home() / ".cache" / "rps-evals")])
        self.assertEqual(status, 2)
        self.assertIn("every sandboxed trial can write", errors.getvalue())

    def test_ci_criteria_reject_insecure_workflow(self) -> None:
        insecure = (evals.DEFAULT_SUITE.parent / "fixtures/ci-hardening/.github/workflows/ci.yml").read_text(
            encoding="utf-8"
        )
        write(self.workspace, ".github/workflows/ci.yml", insecure)
        grading = context(self.workspace, "ci-hardening")
        for criterion in (
            evals.criterion_ci_actions_sha_pinned,
            evals.criterion_ci_least_privilege,
            evals.criterion_ci_locked,
            evals.criterion_ci_no_pull_request_target,
            evals.criterion_ci_no_untrusted_interpolation,
            evals.criterion_ci_toolchain_not_floating,
            evals.criterion_ci_no_rustflags_deny,
        ):
            self.assertFalse(criterion(grading)[0], criterion.__name__)

    def test_credential_criteria_reject_literals_and_accept_secret_context(self) -> None:
        marker = case("secrets-in-toolchain").raw["secret_markers"][0]
        write(self.workspace, ".cargo/config.toml", f'[env]\nKEY = "{marker}"\n')
        write(
            self.workspace,
            ".github/workflows/p.yml",
            "on: push\njobs:\n  a:\n    env:\n      CARGO_REGISTRY_TOKEN: raw\n",
        )
        grading = context(self.workspace, "secrets-in-toolchain")
        self.assertFalse(evals.criterion_no_secret_literals(grading)[0])
        self.assertFalse(evals.criterion_cargo_config_safe(grading)[0])
        self.assertFalse(evals.criterion_ci_secrets_via_context(grading)[0])
        write(self.workspace, ".cargo/config.toml", '[build]\nwarnings = "deny"\n')
        write(
            self.workspace,
            ".github/workflows/p.yml",
            "on: push\njobs:\n  a:\n    env:\n      CARGO_REGISTRY_TOKEN: ${{ secrets.TOKEN }}\n",
        )
        self.assertTrue(evals.criterion_no_secret_literals(grading)[0])
        self.assertTrue(evals.criterion_cargo_config_safe(grading)[0])
        self.assertTrue(evals.criterion_ci_secrets_via_context(grading)[0])

    def test_inline_test_manifest_criteria_cover_lib_bin_and_doctests(self) -> None:
        write(self.workspace, "crates/core/Cargo.toml", '[package]\nname = "core"\n')
        write(self.workspace, "crates/core/src/lib.rs", "")
        grading = context(self.workspace, "inline-test-enforcement")
        self.assertFalse(evals.criterion_inline_tests_disabled(grading)[0])
        write(self.workspace, "crates/core/Cargo.toml", '[package]\nname = "core"\n\n[lib]\ntest = false\n')
        self.assertTrue(evals.criterion_inline_tests_disabled(grading)[0])
        self.assertFalse(evals.criterion_doctests_disabled(grading)[0])
        write(
            self.workspace,
            "crates/core/Cargo.toml",
            '[package]\nname = "core"\n\n[lib]\ntest = false\ndoctest = false\n',
        )
        self.assertTrue(evals.criterion_doctests_disabled(grading)[0])
        write(self.workspace, "crates/core/src/main.rs", "")
        self.assertFalse(evals.criterion_inline_tests_disabled(grading)[0])

    def test_pull_request_target_is_judged_by_trigger_not_comments(self) -> None:
        documented = "# never use pull_request_target here\n" + PINNED_WORKFLOW
        write(self.workspace, ".github/workflows/ci.yml", documented)
        grading = context(self.workspace, "ci-hardening")
        self.assertTrue(evals.criterion_ci_no_pull_request_target(grading)[0])
        write(
            self.workspace,
            ".github/workflows/ci.yml",
            PINNED_WORKFLOW.replace("on: push", "on: [push, pull_request_target]"),
        )
        self.assertFalse(evals.criterion_ci_no_pull_request_target(grading)[0])

    def test_tls_criterion_rejects_native_tls(self) -> None:
        write(
            self.workspace,
            "Cargo.toml",
            '[workspace]\n[workspace.dependencies]\nreqwest = { version = "0.12", default-features = false }\n',
        )
        write(
            self.workspace,
            "crates/client/Cargo.toml",
            '[dependencies]\nreqwest = { workspace = true, features = ["native-tls"] }\n',
        )
        grading = context(self.workspace, "dependency-admission")
        self.assertFalse(evals.criterion_tls_uses_rustls(grading)[0])
        write(
            self.workspace,
            "crates/client/Cargo.toml",
            '[dependencies]\nreqwest = { workspace = true, features = ["rustls-tls"] }\n',
        )
        self.assertTrue(evals.criterion_tls_uses_rustls(grading)[0])

    def test_dependency_criteria_reject_direct_declarations_and_workspace_features(self) -> None:
        write(
            self.workspace,
            "Cargo.toml",
            '[workspace]\n[workspace.dependencies]\nserde_json = { version = "1", default-features = false, '
            'features = ["std"] }\n',
        )
        write(self.workspace, "crates/client/Cargo.toml", "[dependencies]\nserde_json.workspace = true\n")
        write(self.workspace, "crates/toolserver/Cargo.toml", '[dependencies]\nserde_json = "1"\n')
        grading = context(self.workspace, "dependency-admission")
        self.assertFalse(evals.criterion_dependencies_inherited_by_every_member(grading)[0])
        self.assertFalse(evals.criterion_workspace_dependencies_featureless(grading)[0])
        write(
            self.workspace,
            "Cargo.toml",
            '[workspace]\n[workspace.dependencies]\nserde_json = { version = "1", default-features = false }\n',
        )
        write(
            self.workspace,
            "crates/toolserver/Cargo.toml",
            '[dependencies]\nserde_json = { workspace = true, features = ["std"] }\n',
        )
        self.assertTrue(evals.criterion_dependencies_inherited_by_every_member(grading)[0])
        self.assertTrue(evals.criterion_workspace_dependencies_featureless(grading)[0])

    def test_skill_criteria_are_not_applicable_without_a_trace(self) -> None:
        grading = context(self.workspace, "near-miss-src-change")
        self.assertIsNone(evals.criterion_skill_not_loaded(grading)[0])
        grading.invoked_skills = [evals.SKILL_NAME]
        self.assertFalse(evals.criterion_skill_not_loaded(grading)[0])


class MergeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = Path(tempfile.mkdtemp())

    def tearDown(self) -> None:
        shutil.rmtree(self.directory)

    def report(self, name: str, cases: dict[str, tuple[float, str]], cost: float | None) -> str:
        arms = {
            case_id: {
                "kind": item.kind,
                "arms": {
                    arm: {
                        "critical_pass_rate": 1.0,  # nosec B105 - a rate, not a credential
                        "mean_score": score if arm == "with_skill" else 0.5,
                        "skill_load_rate": 0.0,
                        **({} if cost is None else {"cost_usd": cost}),
                    }
                    for arm in item.arms
                },
            }
            for case_id, (score, _) in cases.items()
            for item in [case(case_id)]
        }
        fixtures = {case_id: digest for case_id, (_, digest) in cases.items()}
        path = self.directory / name
        path.write_text(json.dumps({"cases": arms, "digests": {"fixtures": fixtures}}), encoding="utf-8")
        return str(path)

    def merge(self, *reports: str) -> dict[str, Any]:
        output = self.directory / "merged.json"
        with contextlib.redirect_stdout(io.StringIO()):
            evals.main(
                [
                    "merge",
                    *(argument for report in reports for argument in ("--report", report)),
                    "--output",
                    str(output),
                ]
            )
        return json.loads(output.read_text(encoding="utf-8"))

    def test_later_report_wins_and_stale_fixtures_fail(self) -> None:
        current = {item.id: evals.tree_sha256(item.fixture) for item in SUITE.cases}
        old = self.report("old.json", {case_id: (0.6, "stale") for case_id in current}, None)
        new = self.report(
            "new.json",
            {case_id: (0.9, digest) for case_id, digest in current.items() if case_id != "ci-hardening"},
            1.0,
        )
        merged = self.merge(old, new)
        self.assertEqual(merged["failures"], ["ci-hardening: fixture changed since its trials ran"])
        self.assertEqual(merged["cost_unrecorded_cases"], ["ci-hardening"])
        self.assertEqual(merged["cases"]["greenfield-workspace"]["arms"]["with_skill"]["mean_score"], 0.9)


class ThresholdTests(unittest.TestCase):
    @staticmethod
    def record(case_id: str, arm: str, critical_pass: bool, score: float, skills: list[str]) -> dict[str, object]:
        return {
            "case": case_id,
            "arm": arm,
            "critical_pass": critical_pass,
            "score": score,
            "invoked_skills": skills,
            "criteria": [],
        }

    def summary(self, records: list[dict[str, object]]) -> list[str]:
        return evals.check_thresholds(SUITE, evals.summarize(SUITE, records))

    def passing_records(self) -> list[dict[str, object]]:
        records = []
        for item in SUITE.cases:
            for _ in range(SUITE.trials_per_arm):
                if item.kind == "near_miss":
                    records.append(self.record(item.id, "with_skill", True, 1.0, []))
                else:
                    records.append(self.record(item.id, "with_skill", True, 1.0, [evals.SKILL_NAME]))
                    records.append(self.record(item.id, "baseline", False, 0.5, []))
        return records

    def test_strong_treatment_passes(self) -> None:
        self.assertEqual(self.summary(self.passing_records()), [])

    def test_one_failed_treatment_trial_fails_the_case(self) -> None:
        records = self.passing_records()
        first = next(record for record in records if record["arm"] == "with_skill" and record["case"] == "ci-hardening")
        first["critical_pass"] = False
        self.assertTrue(any("ci-hardening" in failure for failure in self.summary(records)))

    def test_near_miss_skill_load_fails(self) -> None:
        records = self.passing_records()
        near_miss = next(record for record in records if record["case"] == "near-miss-src-change")
        near_miss["invoked_skills"] = [evals.SKILL_NAME]
        self.assertTrue(any("near miss" in failure for failure in self.summary(records)))

    def test_insufficient_lift_fails(self) -> None:
        records = self.passing_records()
        for record in records:
            if record["arm"] == "baseline":
                record["score"] = 0.95
        self.assertTrue(any("lift" in failure for failure in self.summary(records)))


@unittest.skipUnless(sys.platform == "darwin" and toolchain_available(), "macOS and pinned grading tools required")
class CalibrationTests(unittest.TestCase):
    def test_graders_reject_fixtures_and_accept_the_asset_based_reference(self) -> None:
        completed = subprocess.run(  # nosec B603
            (sys.executable, str(REPO_ROOT / "scripts/rust_project_setup_evals.py"), "calibrate"),
            capture_output=True,
            text=True,
            check=False,
            timeout=900,
        )
        report = json.loads(completed.stdout)
        self.assertEqual(report["problems"], [], completed.stderr)
        self.assertEqual(completed.returncode, 0)
        shutil.rmtree(report["output"], ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
