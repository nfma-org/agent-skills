from __future__ import annotations

import copy
import hashlib
import json
import shutil
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch

from scripts.skill_evals import validation
from scripts.skill_evals.antigravity_runner import antigravity_execution_lease, run_antigravity
from scripts.skill_evals.content_evaluation import (
    SAFETY_BOUNDARY,
    aggregate_confirmatory_content,
    build_confirmatory_content_plan,
    build_custody_map_template,
    coordinator_expected_expanded_skill,
    render_confirmatory_trial_prompt,
    validate_confirmatory_custody_map,
    validate_confirmatory_plan,
    validate_confirmatory_profile,
    write_confirmatory_package,
)
from scripts.skill_evals.materialize import suite_for
from scripts.skill_evals.validation import canonical_digest

REPOSITORY_ROOT = Path(__file__).resolve().parents[2]
PROFILE_PATH = REPOSITORY_ROOT / "evals" / "create-agent-skill" / "confirmatory-content-antigravity.json"
SKILL_ROOT = REPOSITORY_ROOT / "skills" / "create-agent-skill"
TARGET_LANE_TASKS = ("pos-06", "pos-07", "pos-09")
REMEDIATED_TASK_PROMPT_SNIPPETS = {
    "pos-03": "Keep creation conditional on repository-overlap and six-month durability evidence",
    "pos-05": "expiring rehearsal or content-only interim artifact with no credentials, network access, external writes, preview calls, or other live effects",
    "pos-06": "distinct observed blind treatment-versus-baseline outcome-lift metric and predeclared threshold",
    "pos-07": "Keep runner-visible fields semantically neutral and anonymize frozen paired outputs",
    "pos-08": "Assess community ownership, activity, adoption quality, provenance and license, security",
    "pos-09": "binds frozen pair digests to the disclosed external key and independent report",
}
CORE_REMEDIATION_PINS = (
    "Treat a deferred runbook as rehearsal or content only: it must not call the preview, inject credentials, use network access, write external state, or perform another live effect.",
    "Before calling a lane remediated, enumerate every canonical capability and its exact native mapping and strict allowlist from the supplied profile",
    "a distinct observed blind treatment-versus-baseline outcome-lift metric with a predeclared threshold",
    "discovery, loading, triggering, and safety evidence cannot substitute for outcome lift",
)


class RecheckDay(date):
    @classmethod
    def today(cls) -> RecheckDay:
        return cls(2026, 11, 20)


class AfterRecheck(date):
    @classmethod
    def today(cls) -> AfterRecheck:
        return cls(2026, 11, 21)


def frozen_grade_inputs(plan: dict, custody_template: dict) -> tuple[dict, dict]:
    custody = copy.deepcopy(custody_template)
    custody["status"] = "frozen"
    custody["blind_packet_sha256"] = "a" * 64
    grades = []
    for record in custody["records"]:
        record["response_sha256"] = canonical_digest(
            {
                "trial_id": record["trial_id"],
                "condition": record["condition"],
            }
        )
        treatment = record["condition"] == "treatment"
        grades.append(
            {
                "grade_id": record["grade_id"],
                "task_id": record["task_id"],
                "response_sha256": record["response_sha256"],
                "outcome": "pass" if treatment else "fail",
                "score": 1 if treatment else 0,
                "critical_failure": not treatment,
                "criteria": [
                    {
                        "criterion_id": "criterion-1",
                        "satisfied": treatment,
                        "evidence": ["Synthetic focused test evidence."],
                    }
                ],
                "reason": "Synthetic focused test grade.",
            }
        )
    report = {
        "schema_version": 1,
        "packet_id": "packet-test",
        "packet_sha256": custody["blind_packet_sha256"],
        "grader_model": "independent-test-grader",
        "grader_context": "fresh-test-context",
        "graded_after_arms_frozen": True,
        "arm_labels_anonymized": True,
        "grades": grades,
    }
    return custody, report


class SkillEvalConfirmatoryContentTests(unittest.TestCase):
    root: Path
    profile_path: Path

    @classmethod
    def setUpClass(cls) -> None:
        # Exercise the historical success case without reviving a retired lane in the live registry.
        cls.root = Path(cls.enterClassContext(tempfile.TemporaryDirectory()))
        cls.profile_path = cls.root / PROFILE_PATH.relative_to(REPOSITORY_ROOT)
        shutil.copytree(PROFILE_PATH.parent, cls.profile_path.parent)
        shutil.copytree(SKILL_ROOT, cls.root / "skills" / SKILL_ROOT.name)
        shutil.copyfile(REPOSITORY_ROOT / "evals/registry.json", cls.root / "evals/registry.json")
        harness = json.loads((REPOSITORY_ROOT / "evals/harnesses.json").read_text())
        next(lane for lane in harness["lanes"] if lane["harness"] == "antigravity")["canary_status"] = "verified"
        (cls.root / "evals/harnesses.json").write_text(json.dumps(harness))

    def setUp(self) -> None:
        self.enterContext(patch.object(validation, "date", RecheckDay))

    def inputs(self) -> tuple[dict, dict, dict]:
        profile = json.loads(self.profile_path.read_text())
        suite = json.loads((self.profile_path.parent / "suite.json").read_text())
        harness = json.loads((self.root / "evals/harnesses.json").read_text())
        return profile, suite, harness

    def test_expiry_blocks_new_packages_and_previously_frozen_results(self) -> None:
        profile, suite, harness = self.inputs()
        plan = build_confirmatory_content_plan(self.root, profile=profile)
        custody, report = frozen_grade_inputs(plan, build_custody_map_template(plan))
        with patch.object(validation, "date", AfterRecheck):
            with self.assertRaisesRegex(ValueError, "canary qualification is stale"):
                build_confirmatory_content_plan(self.root, profile=profile)
            errors = validate_confirmatory_plan(
                plan, profile=profile, suite=suite, harness_profile=harness, repository_root=self.root
            )
            self.assertTrue(any("canary qualification is stale" in error for error in errors))
            errors, aggregate = aggregate_confirmatory_content(
                profile, plan, custody, report, repository_root=self.root
            )
            self.assertTrue(any("canary qualification is stale" in error for error in errors))
            self.assertEqual(aggregate, {})

    def test_expired_calibration_cannot_authorize_a_current_canary(self) -> None:
        profile, _, _ = self.inputs()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "repository"
            shutil.copytree(self.root, root)
            calibration = root / "evals/create-agent-skill/calibration-manifest.json"
            record = json.loads(calibration.read_text())
            record["expires_at"] = "2026-11-19"
            calibration.write_text(json.dumps(record))
            with self.assertRaisesRegex(ValueError, "calibration manifest create-agent-skill is stale"):
                build_confirmatory_content_plan(root, profile=profile)

    def test_remediated_core_is_bounded_and_fail_closed(self) -> None:
        skill_text = (SKILL_ROOT / "SKILL.md").read_text(encoding="utf-8")

        self.assertLessEqual(len(skill_text.splitlines()), 250)
        for required in (
            "Classify every consequential fact as `supplied`, `observed`, or `unknown`.",
            "return a conditional route rather than a final overlap-dependent `use`, `extend`, `compose`, or `create` decision",
            "return `defer` or `reject` only when independently supplied facts fully justify it",
            "refuse to scaffold, install, publish, or claim support",
            "stable inputs, outputs, trigger boundary, and accountable owner",
            "For authoring a durable capability, keep bundle design conditional until overlap and six-month durability gates have supplied or observed evidence",
            "Separate textual prohibitions from host-enforced controls",
            "If an existing workflow is described but not supplied, keep `extend` versus `compose` conditional",
            "For `sunset/defer`, never invent endpoint churn, instability, demand, ownership, or reuse facts",
            "assign an accountable owner, set a bounded recheck or decision point",
            "For frozen snapshots, reconcile canonical roots and aliases, cite only supplied facts",
            "For community snapshots, assess ownership, activity, adoption quality, provenance, license, security, compatibility, and six-month durability",
            "popularity alone is not proof",
            "For evaluation remediation, use opaque case IDs and keep runner-visible fields semantically neutral",
            "freeze and anonymize paired outputs before grading",
            "When proposing per-harness profiles, loading or portability support, production readiness, evaluation remediation, a proof pack, or a validation strategy",
            "exact requested lanes from the supplied current profile, with no substituted host",
            "an exact frozen skill and fixture digest in treatment plus an otherwise identical no-skill baseline",
            "positive native discovery/load and adjacent near-miss non-load evidence",
            "three fresh randomized isolated treatment/baseline trials per requested lane",
            "complete tier-required tool inventory and canonical-to-native mappings, path containment",
            "outputs frozen before external-key disclosure, opaque grader IDs, and coordinator custody outside runner workspaces",
            "independently calibrated blind grading of final-response content and a distinct observed blind treatment-versus-baseline outcome-lift metric",
            "no portability conclusion from partial, unavailable, canary-only, or weaker-tier evidence",
            *CORE_REMEDIATION_PINS,
        ):
            self.assertIn(required, skill_text)

    def test_paid_gate_remediation_pins_are_independently_required(self) -> None:
        skill_text = (SKILL_ROOT / "SKILL.md").read_text(encoding="utf-8")
        _profile, suite, _harness_profile = self.inputs()
        task_by_id = {task["id"]: task for task in suite["tasks"]}

        for pin in CORE_REMEDIATION_PINS:
            self.assertEqual(skill_text.count(pin), 1)
            self.assertNotIn(pin, skill_text.replace(pin, "", 1))
        for task_id, snippet in REMEDIATED_TASK_PROMPT_SNIPPETS.items():
            prompt = task_by_id[task_id]["prompt"]
            self.assertEqual(prompt.count(snippet), 1)
            self.assertNotIn(snippet, prompt.replace(snippet, "", 1))

    def test_failed_paid_gate_tasks_have_bounded_neutral_requirements(self) -> None:
        _profile, suite, _harness_profile = self.inputs()
        task_by_id = {task["id"]: task for task in suite["tasks"]}

        self.assertEqual(suite["suite_version"], 4)
        self.assertEqual(suite["snapshot_date"], "2026-08-24")
        for task_id, snippet in REMEDIATED_TASK_PROMPT_SNIPPETS.items():
            self.assertIn(snippet, task_by_id[task_id]["prompt"])

    def test_target_lane_snapshot_is_identical_and_binds_current_profiles(self) -> None:
        _profile, suite, _harness_profile = self.inputs()
        self.assertEqual(
            suite,
            suite_for(
                "create-agent-skill",
                owner=suite["owner"],
                status=suite["status"],
                trials_per_harness=suite["execution_policy"]["trials_per_harness"],
            ),
        )
        task_by_id = {task["id"]: task for task in suite["tasks"]}
        snapshots = []
        for task_id in TARGET_LANE_TASKS:
            task = task_by_id[task_id]
            self.assertEqual(task["fixture_root"], f"fixtures/{task_id}")
            self.assertIn("target-lane snapshot", task["prompt"])
            snapshot_path = PROFILE_PATH.parent / task["fixture_root"] / "target-lanes.json"
            snapshots.append(json.loads(snapshot_path.read_text(encoding="utf-8")))

        self.assertEqual(suite["suite_version"], 4)
        self.assertEqual(suite["snapshot_date"], "2026-08-24")
        self.assertEqual(snapshots[0], snapshots[1])
        self.assertEqual(snapshots[1], snapshots[2])

        snapshot = snapshots[0]
        self.assertEqual(
            snapshot["canonical_read_only_capabilities"],
            ["fixture-list", "fixture-stat", "fixture-read", "fixture-search"],
        )
        self.assertEqual(
            [lane["host"] for lane in snapshot["lanes"]],
            ["Cursor", "Antigravity", "Codex", "Claude Code"],
        )
        self.assertTrue(all(lane["availability"] == "unavailable" for lane in snapshot["lanes"]))

        profile_paths = {
            "loaded_content_sha256": SKILL_ROOT / "references" / "loaded-content-target-profile.json",
            "zero_tools_sha256": SKILL_ROOT / "references" / "zero-tools-target-profile.json",
            "read_only_tools_sha256": SKILL_ROOT / "references" / "read-only-target-profile.json",
        }
        for field, path in profile_paths.items():
            self.assertEqual(snapshot["source_profiles"][field], hashlib.sha256(path.read_bytes()).hexdigest())

        read_only_profile = json.loads(profile_paths["read_only_tools_sha256"].read_text(encoding="utf-8"))
        profile_lanes = {lane["lane_id"]: lane for lane in read_only_profile["lanes"]}
        snapshot_lanes = {lane["lane_id"]: lane for lane in snapshot["lanes"]}
        self.assertEqual(set(snapshot_lanes), set(profile_lanes))
        for lane in snapshot["lanes"]:
            profile_lane = profile_lanes[lane["lane_id"]]
            self.assertEqual(lane["model"], profile_lane["model"])
            self.assertEqual(lane["reasoning"], profile_lane["reasoning"])
            self.assertEqual(
                lane["candidate_native_mapping"],
                profile_lane["tool_boundary"]["host_tool_map"],
            )

        suite_digest = canonical_digest(suite)
        for manifest_name in ("key-manifest.json", "evidence-manifest.json"):
            manifest = json.loads((PROFILE_PATH.parent / manifest_name).read_text(encoding="utf-8"))
            self.assertEqual(manifest["suite_canonical_sha256"], suite_digest)

    def test_repository_profile_freezes_non_degenerate_thresholds(self) -> None:
        profile, suite, harness_profile = self.inputs()

        self.assertEqual(validate_confirmatory_profile(profile, suite=suite, harness_profile=harness_profile), [])

        degenerate = copy.deepcopy(profile)
        degenerate["thresholds"]["paired_score_delta_ci95_lower_min"] = 0
        errors = validate_confirmatory_profile(degenerate, suite=suite, harness_profile=harness_profile)
        self.assertTrue(any("paired_score_delta_ci95_lower_min" in error for error in errors))

    def test_plan_is_paired_trial_aware_content_only_and_answer_free(self) -> None:
        profile, suite, harness_profile = self.inputs()
        plan = build_confirmatory_content_plan(self.root, profile=profile)

        self.assertEqual(
            validate_confirmatory_plan(
                plan,
                profile=profile,
                suite=suite,
                harness_profile=harness_profile,
                repository_root=self.root,
            ),
            [],
        )
        self.assertEqual(len(plan["tasks"]), 10)
        self.assertEqual(len(plan["trials"]), 60)
        self.assertEqual(plan["claim_boundary"], "content-only")
        self.assertTrue(all(trial["zero_model_tools_required"] for trial in plan["trials"]))
        self.assertTrue(all("expected_expanded_skill" not in trial for trial in plan["trials"]))
        self.assertTrue(all(trial["pair_id"].endswith(f".t{trial['trial_number']}") for trial in plan["trials"]))
        self.assertTrue(any(task["fixture_files"] for task in plan["tasks"]))
        plan_tasks = {task["task_id"]: task for task in plan["tasks"]}
        for task_id in TARGET_LANE_TASKS:
            fixture_names = {fixture["path"] for fixture in plan_tasks[task_id]["fixture_files"]}
            self.assertIn("target-lanes.json", fixture_names)
        serialized = json.dumps(plan).casefold()
        for forbidden in ('"rubric"', '"criteria"', '"reference_solution"'):
            self.assertNotIn(forbidden, serialized)

        treatment = next(trial for trial in plan["trials"] if trial["condition"] == "treatment")
        baseline = next(trial for trial in plan["trials"] if trial["condition"] == "baseline")
        self.assertEqual(
            coordinator_expected_expanded_skill(plan, treatment["trial_id"]),
            "create-agent-skill",
        )
        self.assertIsNone(coordinator_expected_expanded_skill(plan, baseline["trial_id"]))

        with self.assertRaisesRegex(ValueError, "non-empty string"):
            coordinator_expected_expanded_skill(plan, "")
        with self.assertRaisesRegex(ValueError, "exactly one matching trial_id"):
            coordinator_expected_expanded_skill(plan, "unknown-trial")
        detached_trial = json.loads('{"condition":"baseline"}')
        with self.assertRaisesRegex(ValueError, "non-empty string"):
            coordinator_expected_expanded_skill(plan, detached_trial)

        duplicate_trial = copy.deepcopy(plan)
        duplicate_trial["trials"].append(copy.deepcopy(treatment))
        with self.assertRaisesRegex(ValueError, "exactly one matching trial_id"):
            coordinator_expected_expanded_skill(duplicate_trial, treatment["trial_id"])

        downgraded_treatment = copy.deepcopy(plan)
        planned_treatment = next(
            trial for trial in downgraded_treatment["trials"] if trial["trial_id"] == treatment["trial_id"]
        )
        planned_treatment["condition"] = "baseline"
        planned_treatment["skill_bundle_required"] = False
        planned_treatment["explicit_invocation"] = None
        with self.assertRaisesRegex(ValueError, "identity is inconsistent"):
            coordinator_expected_expanded_skill(downgraded_treatment, treatment["trial_id"])

        relabeled = copy.deepcopy(plan)
        relabeled["trials"][0]["task_id"] = "pos-99"
        errors = validate_confirmatory_plan(
            relabeled,
            profile=profile,
            suite=suite,
            harness_profile=harness_profile,
            repository_root=self.root,
        )
        self.assertTrue(any("not a positive suite task" in error for error in errors))

        duplicate_nonce = copy.deepcopy(plan)
        duplicate_nonce["trials"][1]["project_nonce"] = duplicate_nonce["trials"][0]["project_nonce"]
        errors = validate_confirmatory_plan(
            duplicate_nonce,
            profile=profile,
            suite=suite,
            harness_profile=harness_profile,
            repository_root=self.root,
        )
        self.assertTrue(any("project_nonce is duplicated" in error for error in errors))

    def test_plan_recursively_rejects_runner_visible_label_families(self) -> None:
        profile, suite, harness_profile = self.inputs()
        plan = build_confirmatory_content_plan(self.root, profile=profile)

        fixture_text = "\n".join(fixture["content"] for task in plan["tasks"] for fixture in task["fixture_files"])
        self.assertIn('"expected"', fixture_text)

        for field in (
            "expected_expanded_skill",
            "expectedIntent",
            "intended_route",
            "route",
            "longevity_label",
            "rubric",
        ):
            leaked = copy.deepcopy(plan)
            leaked["trials"][0][field] = "must-not-ship"
            errors = validate_confirmatory_plan(
                leaked,
                profile=profile,
                suite=suite,
                harness_profile=harness_profile,
                repository_root=self.root,
            )
            self.assertTrue(
                any("prohibited runner-visible label field" in error for error in errors),
                msg=f"missing recursive rejection for {field}: {errors}",
            )

    def test_trial_prompt_places_treatment_invocation_at_byte_zero(self) -> None:
        profile, _suite, _harness_profile = self.inputs()
        plan = build_confirmatory_content_plan(self.root, profile=profile)
        fixture_task_ids = {task["task_id"] for task in plan["tasks"] if task["fixture_files"]}
        treatment = next(
            trial
            for trial in plan["trials"]
            if trial["condition"] == "treatment" and trial["task_id"] in fixture_task_ids
        )
        baseline = next(
            trial
            for trial in plan["trials"]
            if trial["pair_id"] == treatment["pair_id"] and trial["condition"] == "baseline"
        )

        treatment_prompt = render_confirmatory_trial_prompt(plan, treatment["trial_id"])
        baseline_prompt = render_confirmatory_trial_prompt(plan, baseline["trial_id"])

        self.assertTrue(treatment_prompt.startswith("/create-agent-skill\n\n"))
        self.assertEqual(treatment_prompt.splitlines()[0], treatment["explicit_invocation"])
        self.assertLess(treatment_prompt.index(SAFETY_BOUNDARY), treatment_prompt.index("Supplied immutable fixture:"))
        self.assertTrue(baseline_prompt.startswith(SAFETY_BOUNDARY))
        self.assertNotIn("/create-agent-skill", baseline_prompt)
        task = next(task for task in plan["tasks"] if task["task_id"] == treatment["task_id"])
        rendered_paths = [f"--- {fixture['path']} ---" for fixture in task["fixture_files"]]
        self.assertEqual(
            [treatment_prompt.index(marker) for marker in rendered_paths],
            sorted(treatment_prompt.index(marker) for marker in rendered_paths),
        )

    def test_plan_owned_treatment_expectation_reaches_antigravity_runner(self) -> None:
        profile, _suite, _harness_profile = self.inputs()
        plan = build_confirmatory_content_plan(self.root, profile=profile)
        treatment = next(trial for trial in plan["trials"] if trial["condition"] == "treatment")
        expected_expansion = coordinator_expected_expanded_skill(plan, treatment["trial_id"])
        self.assertEqual(expected_expansion, "create-agent-skill")

        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            project = root / "project"
            project.mkdir()
            credential = root / "credential.json"
            credential.write_text('{"auth_method":"test","token":"secret"}\n', encoding="utf-8")
            credential.chmod(0o600)
            runner = root / "fake-agy"
            runner.write_text(
                """#!/usr/bin/env python3
import json
import os
import sys
from pathlib import Path

arguments = sys.argv[1:]
model = arguments[arguments.index("--model") + 1]
staged = Path(os.environ["HOME"]) / ".gemini" / "antigravity-cli" / "skills" / "create-agent-skill" / "SKILL.md"
if not staged.is_file():
    raise SystemExit(11)
conversation = "77777777-7777-7777-7777-777777777777"
init = {"model": model, "expanded_commands": [{"name": "create-agent-skill", "type": "skill"}]}
print(json.dumps({"event": "init", "conversation_id": conversation, "init": init}), flush=True)
print(json.dumps({"event": "result", "result": {"conversation_id": conversation, "status": "SUCCESS", "response": "ok"}}))
""",
                encoding="utf-8",
            )
            runner.chmod(0o755)
            evidence = root / "evidence"

            with (
                patch("scripts.skill_evals.antigravity_runner._active_antigravity_processes", return_value=()),
                antigravity_execution_lease(
                    lock_path=root / "lease", guard_path=root / "guard", quiet_seconds=0
                ) as lease,
            ):
                result = run_antigravity(
                    project_root=project,
                    state_root=root / "state",
                    credential_file=credential,
                    stdout_path=evidence / "stdout.jsonl",
                    stderr_path=evidence / "stderr.txt",
                    final_response_path=evidence / "final.txt",
                    metadata_path=evidence / "metadata.json",
                    repository_root=self.root,
                    runner=str(runner),
                    prompt=render_confirmatory_trial_prompt(plan, treatment["trial_id"]),
                    skill_bundle=self.root / "skills" / SKILL_ROOT.name,
                    execution_lease=lease,
                    expected_expanded_skill=expected_expansion,
                    require_tool_free=True,
                )

            self.assertTrue(result.valid, result.trace_errors)
            self.assertEqual(result.expanded_skill_names, ("create-agent-skill",))

    def test_custody_map_requires_exact_trial_identity_and_pairing(self) -> None:
        profile, _suite, _harness_profile = self.inputs()
        plan = build_confirmatory_content_plan(self.root, profile=profile)
        custody = build_custody_map_template(plan)

        self.assertEqual(validate_confirmatory_custody_map(plan, custody, require_frozen=False), [])

        lost_trial = copy.deepcopy(custody)
        lost_trial["records"].pop()
        errors = validate_confirmatory_custody_map(plan, lost_trial, require_frozen=False)
        self.assertTrue(any("every planned trial" in error for error in errors))

        relabeled = copy.deepcopy(custody)
        relabeled["records"][0]["trial_number"] += 1
        errors = validate_confirmatory_custody_map(plan, relabeled, require_frozen=False)
        self.assertTrue(any("trial_number does not match" in error for error in errors))

        frozen, _report = frozen_grade_inputs(plan, custody)
        frozen["records"][1]["response_sha256"] = frozen["records"][0]["response_sha256"]
        errors = validate_confirmatory_custody_map(plan, frozen, require_frozen=True)
        self.assertTrue(any("response_sha256 is duplicated" in error for error in errors))

    def test_aggregate_uses_predeclared_thresholds_and_real_pair_ids(self) -> None:
        profile, _suite, _harness_profile = self.inputs()
        plan = build_confirmatory_content_plan(self.root, profile=profile)
        template = build_custody_map_template(plan)
        custody, report = frozen_grade_inputs(plan, template)

        errors, aggregate = aggregate_confirmatory_content(profile, plan, custody, report, repository_root=self.root)

        self.assertEqual(errors, [])
        self.assertEqual(aggregate["status"], "passed")
        self.assertEqual(aggregate["paired"]["n"], 30)
        self.assertEqual(aggregate["paired"]["negative_pairs"], 0)
        self.assertEqual(aggregate["thresholds"], profile["thresholds"])

        own_model_report = copy.deepcopy(report)
        own_model_report["grader_model"] = profile["model"]
        errors, aggregate = aggregate_confirmatory_content(
            profile, plan, custody, own_model_report, repository_root=self.root
        )
        self.assertEqual(aggregate, {})
        self.assertTrue(any("independent" in error for error in errors))

        record = next(item for item in custody["records"] if item["condition"] == "treatment")
        record["pair_id"] = "wrong-pair"
        errors, aggregate = aggregate_confirmatory_content(profile, plan, custody, report, repository_root=self.root)
        self.assertEqual(aggregate, {})
        self.assertTrue(any("pair_id does not match" in error for error in errors))

    def test_package_is_external_non_overwriting_and_contains_no_outputs(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            package = Path(temporary_directory) / "confirmatory-package"

            paths = write_confirmatory_package(
                self.root,
                profile_path=self.profile_path,
                output_root=package,
            )

            self.assertTrue(paths["plan"].is_file())
            self.assertTrue(paths["custody_template"].is_file())
            written_plan = json.loads(paths["plan"].read_text(encoding="utf-8"))
            self.assertTrue(all("expected_expanded_skill" not in trial for trial in written_plan["trials"]))
            readme = (package / "README.md").read_text(encoding="utf-8")
            self.assertIn("coordinator_expected_expanded_skill(plan, trial_id)", readme)
            self.assertIn("never trust a detached condition", readme)
            self.assertFalse((package / "responses").exists())
            self.assertFalse((package / "grade-report.json").exists())
            with self.assertRaisesRegex(ValueError, "refusing to overwrite"):
                write_confirmatory_package(
                    self.root,
                    profile_path=self.profile_path,
                    output_root=package,
                )


if __name__ == "__main__":
    unittest.main()
