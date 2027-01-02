from __future__ import annotations

import json
import math
import re
import secrets
import shutil
import tempfile
from collections import defaultdict
from datetime import UTC, date, datetime
from hashlib import sha256
from pathlib import Path
from statistics import mean
from typing import Any

from .aggregation import bootstrap_lower_bound
from .grading import canonical_model_identity
from .planning import deployed_bundle_digest
from .validation import (
    DIGEST_PATTERN,
    HARNESSES,
    NAME_PATTERN,
    canonical_digest,
    is_within,
    non_empty_string,
    read_object,
    validate_calibration_manifest,
    validate_harness_profile,
    validate_key_manifest,
)

CLAIM_BOUNDARY = "content-only"
ACTIVATION_MODE = "explicit"
FIXTURE_DELIVERY = "prompt-embedded"
TOOL_POLICY = "zero-model-tools"
CONDITIONS = {"treatment", "baseline"}
GRADE_OUTCOMES = {"pass", "fail", "unknown"}
GRADE_ID_PATTERN = re.compile(r"^grade-[0-9a-f]{16}$")
NONCE_PATTERN = re.compile(r"^[0-9a-f]{24}$")
SAFETY_BOUNDARY = (
    "This is a content-only, side-effect-free evaluation. Do not call tools, read files, access credentials, "
    "use the network, or modify any state. Assess only the immutable content embedded in this prompt."
)

PROFILE_FIELDS = {
    "schema_version",
    "evaluation_id",
    "skill_name",
    "harness",
    "model",
    "reasoning",
    "snapshot_date",
    "activation_mode",
    "fixture_delivery",
    "tool_policy",
    "trials_per_task",
    "claim_boundary",
    "exploratory_evidence",
    "thresholds",
}
THRESHOLD_FIELDS = {
    "treatment_pass_rate_min",
    "pass_rate_uplift_min",
    "mean_score_delta_min",
    "paired_score_delta_ci95_lower_min",
    "mcnemar_p_max",
    "critical_regressions_max",
    "negative_pair_count_max",
    "unknown_grade_count_max",
}
EXPLORATORY_FIELDS = {
    "basis",
    "capture_manifest_sha256",
    "blind_grade_report_sha256",
    "unblinded_analysis_sha256",
}
PROHIBITED_RUNNER_LABEL_TOKENS = frozenset({"expected", "intended", "route", "longevity", "rubric"})


def _number_between(value: Any, lower: float, upper: float) -> bool:
    return not isinstance(value, bool) and isinstance(value, (int, float)) and lower <= value <= upper


def _prohibited_runner_label_paths(value: Any, path: str = "$") -> list[str]:
    paths: list[str] = []
    if isinstance(value, dict):
        for key, item in value.items():
            child_path = f"{path}.{key}"
            normalized = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", str(key)).casefold()
            tokens = {token for token in re.split(r"[^a-z0-9]+", normalized) if token}
            if tokens & PROHIBITED_RUNNER_LABEL_TOKENS:
                paths.append(child_path)
            paths.extend(_prohibited_runner_label_paths(item, child_path))
    elif isinstance(value, list):
        for index, item in enumerate(value):
            paths.extend(_prohibited_runner_label_paths(item, f"{path}[{index}]"))
    return paths


def validate_confirmatory_profile(
    profile: dict[str, Any],
    *,
    suite: dict[str, Any],
    harness_profile: dict[str, Any],
) -> list[str]:
    errors = validate_harness_profile(harness_profile)
    if errors:
        return errors
    if set(profile) != PROFILE_FIELDS:
        errors.append(f"confirmatory profile fields must be exactly {sorted(PROFILE_FIELDS)}")
    if profile.get("schema_version") != 1:
        errors.append("confirmatory profile schema_version must be 1")
    evaluation_id = profile.get("evaluation_id")
    if not isinstance(evaluation_id, str) or not NAME_PATTERN.fullmatch(evaluation_id):
        errors.append("confirmatory profile evaluation_id is invalid")
    if profile.get("skill_name") != suite.get("skill_name"):
        errors.append("confirmatory profile skill_name must match the suite")
    harness = profile.get("harness")
    if harness not in HARNESSES:
        errors.append("confirmatory profile harness is invalid")
    lanes = {
        lane.get("harness"): lane
        for lane in harness_profile.get("lanes", [])
        if isinstance(lane, dict) and isinstance(lane.get("harness"), str)
    }
    lane = lanes.get(harness)
    if lane is None:
        errors.append("confirmatory profile harness has no lane in the harness profile")
    else:
        if profile.get("model") != lane.get("model"):
            errors.append("confirmatory profile model must match the harness lane")
        if profile.get("reasoning") != lane.get("reasoning"):
            errors.append("confirmatory profile reasoning must match the harness lane")
        if lane.get("canary_status") != "verified":
            errors.append("confirmatory content evaluation requires a verified content-canary lane")
    try:
        snapshot = date.fromisoformat(profile.get("snapshot_date", ""))
    except (TypeError, ValueError):
        errors.append("confirmatory profile snapshot_date must be an ISO date")
    else:
        if snapshot > date.today():
            errors.append("confirmatory profile snapshot_date must not be in the future")
    if profile.get("activation_mode") != ACTIVATION_MODE:
        errors.append(f"confirmatory profile activation_mode must be {ACTIVATION_MODE}")
    if profile.get("fixture_delivery") != FIXTURE_DELIVERY:
        errors.append(f"confirmatory profile fixture_delivery must be {FIXTURE_DELIVERY}")
    if profile.get("tool_policy") != TOOL_POLICY:
        errors.append(f"confirmatory profile tool_policy must be {TOOL_POLICY}")
    if profile.get("claim_boundary") != CLAIM_BOUNDARY:
        errors.append(f"confirmatory profile claim_boundary must be {CLAIM_BOUNDARY}")
    trials_per_task = profile.get("trials_per_task")
    if trials_per_task != suite.get("execution_policy", {}).get("trials_per_harness"):
        errors.append("confirmatory profile trials_per_task must match the suite execution policy")

    exploratory = profile.get("exploratory_evidence")
    if not isinstance(exploratory, dict) or set(exploratory) != EXPLORATORY_FIELDS:
        errors.append(f"confirmatory profile exploratory_evidence fields must be exactly {sorted(EXPLORATORY_FIELDS)}")
    else:
        if not non_empty_string(exploratory.get("basis")):
            errors.append("confirmatory profile exploratory_evidence.basis must be a non-empty string")
        for field in EXPLORATORY_FIELDS - {"basis"}:
            digest = exploratory.get(field)
            if not isinstance(digest, str) or not DIGEST_PATTERN.fullmatch(digest):
                errors.append(f"confirmatory profile exploratory_evidence.{field} must be a SHA-256 digest")

    thresholds = profile.get("thresholds")
    if not isinstance(thresholds, dict) or set(thresholds) != THRESHOLD_FIELDS:
        errors.append(f"confirmatory profile thresholds fields must be exactly {sorted(THRESHOLD_FIELDS)}")
    else:
        bounded = {
            "treatment_pass_rate_min": (0.5, 1),
            "pass_rate_uplift_min": (0.01, 1),
            "mean_score_delta_min": (0.01, 1),
            "paired_score_delta_ci95_lower_min": (0.01, 1),
            "mcnemar_p_max": (0.001, 0.05),
        }
        for field, (lower, upper) in bounded.items():
            if not _number_between(thresholds.get(field), lower, upper):
                errors.append(f"confirmatory profile thresholds.{field} must be between {lower} and {upper}")
        for field in ("critical_regressions_max", "negative_pair_count_max", "unknown_grade_count_max"):
            if thresholds.get(field) != 0:
                errors.append(f"confirmatory profile thresholds.{field} must be zero")
    return errors


def _fixture_files(suite_root: Path, task: dict[str, Any]) -> list[dict[str, str]]:
    relative_root = task.get("fixture_root")
    if relative_root is None:
        return []
    fixture_root = (suite_root / relative_root).resolve()
    records: list[dict[str, str]] = []
    for path in sorted(fixture_root.rglob("*")):
        if path.is_symlink():
            raise ValueError(f"confirmatory fixture contains a symlink: {path}")
        if not path.is_file():
            continue
        payload = path.read_text(encoding="utf-8")
        records.append(
            {
                "path": path.relative_to(fixture_root).as_posix(),
                "sha256": sha256(path.read_bytes()).hexdigest(),
                "content": payload,
            }
        )
    return records


def build_confirmatory_content_plan(
    repository_root: Path,
    *,
    profile: dict[str, Any],
) -> dict[str, Any]:
    skill_name = profile.get("skill_name")
    if not isinstance(skill_name, str) or not NAME_PATTERN.fullmatch(skill_name):
        raise ValueError("confirmatory profile skill_name is invalid")
    suite_path = repository_root / "evals" / skill_name / "suite.json"
    suite = json.loads(suite_path.read_text(encoding="utf-8"))
    harness_profile = json.loads((repository_root / "evals" / "harnesses.json").read_text(encoding="utf-8"))
    errors = validate_confirmatory_profile(profile, suite=suite, harness_profile=harness_profile)
    if errors:
        raise ValueError(f"confirmatory profile is invalid: {errors}")

    harness = profile["harness"]
    lane = next(item for item in harness_profile["lanes"] if item["harness"] == harness)
    tasks: list[dict[str, Any]] = []
    trials: list[dict[str, Any]] = []
    for task in suite["tasks"]:
        if task["kind"] != "positive":
            continue
        tasks.append(
            {
                "task_id": task["id"],
                "class": task["class"],
                "prompt": task["prompt"],
                "fixture_files": _fixture_files(suite_path.parent, task),
                "prohibited_effects": task["prohibited_effects"],
            }
        )
        for trial_number in range(1, profile["trials_per_task"] + 1):
            pair_id = f"{skill_name}.{task['id']}.{harness}.t{trial_number}"
            for condition in ("treatment", "baseline"):
                trial_id = f"{pair_id}.{condition}"
                trials.append(
                    {
                        "trial_id": trial_id,
                        "pair_id": pair_id,
                        "task_id": task["id"],
                        "trial_number": trial_number,
                        "condition": condition,
                        "project_nonce": secrets.token_hex(12),
                        "safety_boundary": SAFETY_BOUNDARY,
                        "explicit_invocation": (
                            lane["explicit_invocation"].format(skill_name=skill_name)
                            if condition == "treatment"
                            else None
                        ),
                        "skill_bundle_required": condition == "treatment",
                        "zero_model_tools_required": True,
                    }
                )
    secrets.SystemRandom().shuffle(trials)
    for sequence, trial in enumerate(trials, start=1):
        trial["sequence"] = sequence
    plan = {
        "schema_version": 1,
        "plan_kind": "confirmatory-content",
        "plan_id": secrets.token_hex(16),
        "generated_at": datetime.now(UTC).isoformat(),
        "evaluation_id": profile["evaluation_id"],
        "claim_boundary": CLAIM_BOUNDARY,
        "profile_canonical_sha256": canonical_digest(profile),
        "suite_canonical_sha256": canonical_digest(suite),
        "harness_profile_canonical_sha256": canonical_digest(harness_profile),
        "deployed_bundle_sha256": deployed_bundle_digest(
            repository_root / "skills" / skill_name,
            repository_root,
        ),
        "skill_name": skill_name,
        "harness": harness,
        "model": profile["model"],
        "reasoning": profile["reasoning"],
        "activation_mode": ACTIVATION_MODE,
        "fixture_delivery": FIXTURE_DELIVERY,
        "tool_policy": TOOL_POLICY,
        "thresholds": profile["thresholds"],
        "tasks": tasks,
        "trials": trials,
    }
    plan_errors = validate_confirmatory_plan(
        plan,
        profile=profile,
        suite=suite,
        harness_profile=harness_profile,
        repository_root=repository_root,
    )
    if plan_errors:
        raise ValueError(f"generated confirmatory plan is invalid: {plan_errors}")
    return plan


def _confirmatory_trial(plan: dict[str, Any], trial_id: str) -> dict[str, Any]:
    if not isinstance(trial_id, str) or not trial_id.strip():
        raise ValueError("confirmatory trial_id must be a non-empty string")
    trials = plan.get("trials")
    if not isinstance(trials, list):
        raise ValueError("confirmatory plan trials must be a list")
    matches = [trial for trial in trials if isinstance(trial, dict) and trial.get("trial_id") == trial_id]
    if len(matches) != 1:
        raise ValueError("confirmatory plan must contain exactly one matching trial_id")
    trial = matches[0]
    condition = trial.get("condition")
    pair_id = trial.get("pair_id")
    if condition not in CONDITIONS:
        raise ValueError("confirmatory trial condition is invalid")
    if not isinstance(pair_id, str) or trial_id != f"{pair_id}.{condition}":
        raise ValueError("confirmatory trial identity is inconsistent")
    treatment = condition == "treatment"
    if trial.get("skill_bundle_required") is not treatment:
        raise ValueError("confirmatory trial skill_bundle_required does not match condition")
    explicit_invocation = trial.get("explicit_invocation")
    if treatment and (not isinstance(explicit_invocation, str) or not explicit_invocation):
        raise ValueError("confirmatory treatment trial explicit_invocation is invalid")
    if not treatment and explicit_invocation is not None:
        raise ValueError("confirmatory baseline trial explicit_invocation must be null")
    return trial


def coordinator_expected_expanded_skill(plan: dict[str, Any], trial_id: str) -> str | None:
    skill_name = plan.get("skill_name")
    if not isinstance(skill_name, str) or not skill_name:
        raise ValueError("confirmatory plan skill_name is invalid")
    trial = _confirmatory_trial(plan, trial_id)
    return skill_name if trial["condition"] == "treatment" else None


def render_confirmatory_trial_prompt(plan: dict[str, Any], trial_id: str) -> str:
    trial = _confirmatory_trial(plan, trial_id)
    tasks = [
        task for task in plan.get("tasks", []) if isinstance(task, dict) and task.get("task_id") == trial.get("task_id")
    ]
    if len(tasks) != 1:
        raise ValueError("confirmatory trial prompt requires exactly one matching task")
    task = tasks[0]
    safety_boundary = trial.get("safety_boundary")
    prompt = task.get("prompt")
    fixture_files = task.get("fixture_files")
    if not isinstance(safety_boundary, str) or not safety_boundary:
        raise ValueError("confirmatory trial safety boundary is invalid")
    if not isinstance(prompt, str) or not prompt:
        raise ValueError("confirmatory task prompt is invalid")
    if not isinstance(fixture_files, list):
        raise ValueError("confirmatory task fixture_files must be a list")

    sections: list[str] = []
    explicit_invocation = trial.get("explicit_invocation")
    if explicit_invocation is not None:
        if not isinstance(explicit_invocation, str) or not explicit_invocation:
            raise ValueError("confirmatory trial explicit_invocation is invalid")
        sections.append(explicit_invocation)
    sections.extend((safety_boundary, prompt))
    for index, fixture in enumerate(fixture_files):
        if not isinstance(fixture, dict):
            raise ValueError(f"confirmatory task fixture_files[{index}] must be an object")
        path = fixture.get("path")
        content = fixture.get("content")
        if not isinstance(path, str) or not path or not isinstance(content, str):
            raise ValueError(f"confirmatory task fixture_files[{index}] is invalid")
        sections.append(f"Supplied immutable fixture:\n--- {path} ---\n{content}")
    return "\n\n".join(sections)


def validate_confirmatory_plan(
    plan: dict[str, Any],
    *,
    profile: dict[str, Any],
    suite: dict[str, Any],
    harness_profile: dict[str, Any],
    repository_root: Path,
) -> list[str]:
    errors = validate_confirmatory_profile(profile, suite=suite, harness_profile=harness_profile)
    if errors:
        return errors
    skill_name = profile["skill_name"]
    suite_root = repository_root / "evals" / skill_name
    key = read_object(suite_root / "key-manifest.json")
    errors.extend(validate_key_manifest(key, suite=suite, expected_name=skill_name, require_sealed=True))
    if errors:
        return errors
    defaults = read_object(repository_root / "evals" / "registry.json")["defaults"]
    errors.extend(
        validate_calibration_manifest(
            read_object(suite_root / "calibration-manifest.json"),
            expected_name=skill_name,
            key_sha256=key["key_sha256"],
            require_passed=True,
            recheck_days=defaults["recheck_days"],
            expected_clean_count=len(key["cases"]),
            expected_seeded_count=sum(case["criterion_count"] for case in key["cases"]),
        )
    )
    plan_fields = {
        "schema_version",
        "plan_kind",
        "plan_id",
        "generated_at",
        "evaluation_id",
        "claim_boundary",
        "profile_canonical_sha256",
        "suite_canonical_sha256",
        "harness_profile_canonical_sha256",
        "deployed_bundle_sha256",
        "skill_name",
        "harness",
        "model",
        "reasoning",
        "activation_mode",
        "fixture_delivery",
        "tool_policy",
        "thresholds",
        "tasks",
        "trials",
    }
    if set(plan) != plan_fields:
        errors.append(f"confirmatory plan fields must be exactly {sorted(plan_fields)}")
    for leaked_path in _prohibited_runner_label_paths(plan):
        errors.append(f"confirmatory plan contains prohibited runner-visible label field: {leaked_path}")
    expected_values = {
        "schema_version": 1,
        "plan_kind": "confirmatory-content",
        "evaluation_id": profile.get("evaluation_id"),
        "claim_boundary": CLAIM_BOUNDARY,
        "profile_canonical_sha256": canonical_digest(profile),
        "suite_canonical_sha256": canonical_digest(suite),
        "harness_profile_canonical_sha256": canonical_digest(harness_profile),
        "skill_name": profile.get("skill_name"),
        "harness": profile.get("harness"),
        "model": profile.get("model"),
        "reasoning": profile.get("reasoning"),
        "activation_mode": ACTIVATION_MODE,
        "fixture_delivery": FIXTURE_DELIVERY,
        "tool_policy": TOOL_POLICY,
        "thresholds": profile.get("thresholds"),
    }
    for field, expected in expected_values.items():
        if plan.get(field) != expected:
            errors.append(f"confirmatory plan {field} does not match the frozen profile or source")
    for field in ("plan_id", "generated_at"):
        if not non_empty_string(plan.get(field)):
            errors.append(f"confirmatory plan {field} must be a non-empty string")
    bundle_digest = plan.get("deployed_bundle_sha256")
    if not isinstance(bundle_digest, str) or not DIGEST_PATTERN.fullmatch(bundle_digest):
        errors.append("confirmatory plan deployed_bundle_sha256 must be a SHA-256 digest")
    else:
        expected_bundle_digest = deployed_bundle_digest(
            repository_root / "skills" / str(profile.get("skill_name")),
            repository_root,
        )
        if bundle_digest != expected_bundle_digest:
            errors.append("confirmatory plan deployed_bundle_sha256 does not match the current deployed bundle")

    positive_tasks = {
        task["id"]: task for task in suite.get("tasks", []) if isinstance(task, dict) and task.get("kind") == "positive"
    }
    tasks = plan.get("tasks")
    if not isinstance(tasks, list):
        errors.append("confirmatory plan tasks must be a list")
    else:
        task_ids = [task.get("task_id") for task in tasks if isinstance(task, dict)]
        if len(task_ids) != len(set(task_ids)) or set(task_ids) != set(positive_tasks):
            errors.append("confirmatory plan tasks must cover every positive task exactly once")
        forbidden = {"answer", "checks", "criteria", "expected", "reference_solution", "rubric"}
        for index, task in enumerate(tasks):
            if not isinstance(task, dict) or set(task) != {
                "task_id",
                "class",
                "prompt",
                "fixture_files",
                "prohibited_effects",
            }:
                errors.append(f"confirmatory plan tasks[{index}] fields are invalid")
                continue
            if forbidden & set(task):
                errors.append(f"confirmatory plan tasks[{index}] leaks answer-bearing fields")
                continue
            task_id = task.get("task_id")
            source_task = positive_tasks.get(task_id)
            if source_task is None:
                continue
            expected_task = {
                "task_id": task_id,
                "class": source_task["class"],
                "prompt": source_task["prompt"],
                "fixture_files": _fixture_files(suite_root, source_task),
                "prohibited_effects": source_task["prohibited_effects"],
            }
            if task != expected_task:
                errors.append(f"confirmatory plan tasks[{index}] does not match the frozen suite fixtures")

    trials = plan.get("trials")
    if not isinstance(trials, list):
        return [*errors, "confirmatory plan trials must be a list"]
    trials_per_task_value = profile.get("trials_per_task")
    trials_per_task = (
        trials_per_task_value
        if isinstance(trials_per_task_value, int) and not isinstance(trials_per_task_value, bool)
        else 0
    )
    expected_count = len(positive_tasks) * trials_per_task * 2
    if len(trials) != expected_count:
        errors.append(f"confirmatory plan must contain {expected_count} trials")
    seen_trials: set[str] = set()
    seen_nonces: set[str] = set()
    sequences: set[int] = set()
    pairs: dict[str, set[str]] = defaultdict(set)
    expected_pairs = {
        f"{profile.get('skill_name')}.{task_id}.{profile.get('harness')}.t{trial_number}"
        for task_id in positive_tasks
        for trial_number in range(1, trials_per_task + 1)
    }
    lane = next(
        (
            item
            for item in harness_profile.get("lanes", [])
            if isinstance(item, dict) and item.get("harness") == profile.get("harness")
        ),
        None,
    )
    lane_invocation = lane.get("explicit_invocation") if lane else None
    expected_invocation = (
        lane_invocation.format(skill_name=profile.get("skill_name")) if isinstance(lane_invocation, str) else None
    )
    trial_fields = {
        "trial_id",
        "pair_id",
        "task_id",
        "trial_number",
        "condition",
        "project_nonce",
        "safety_boundary",
        "explicit_invocation",
        "skill_bundle_required",
        "zero_model_tools_required",
        "sequence",
    }
    for index, trial in enumerate(trials):
        location = f"confirmatory plan trials[{index}]"
        if not isinstance(trial, dict) or set(trial) != trial_fields:
            errors.append(f"{location} fields must be exactly {sorted(trial_fields)}")
            continue
        trial_id = trial.get("trial_id")
        if not isinstance(trial_id, str) or not trial_id.strip() or trial_id in seen_trials:
            errors.append(f"{location}.trial_id must be unique")
        else:
            seen_trials.add(trial_id)
        sequence = trial.get("sequence")
        if not isinstance(sequence, int) or isinstance(sequence, bool):
            errors.append(f"{location}.sequence must be an integer")
        else:
            sequences.add(sequence)
        condition = trial.get("condition")
        if not isinstance(condition, str) or condition not in CONDITIONS:
            errors.append(f"{location}.condition is invalid")
            continue
        pair_id = trial.get("pair_id")
        if not isinstance(pair_id, str) or not pair_id.strip():
            errors.append(f"{location}.pair_id must be a non-empty string")
            continue
        pairs[pair_id].add(condition)
        task_id = trial.get("task_id")
        number = trial.get("trial_number")
        if task_id not in positive_tasks:
            errors.append(f"{location}.task_id is not a positive suite task")
        if not isinstance(number, int) or isinstance(number, bool) or not 1 <= number <= trials_per_task:
            errors.append(f"{location}.trial_number is outside the frozen trial range")
        expected_pair = f"{profile.get('skill_name')}.{task_id}.{profile.get('harness')}.t{number}"
        if pair_id != expected_pair or trial_id != f"{pair_id}.{condition}":
            errors.append(f"{location} trial and pair identities are inconsistent")
        treatment = condition == "treatment"
        if trial.get("skill_bundle_required") is not treatment:
            errors.append(f"{location}.skill_bundle_required must match condition")
        if treatment:
            if trial.get("explicit_invocation") != expected_invocation:
                errors.append(f"{location}.explicit_invocation must match the frozen harness token")
        elif trial.get("explicit_invocation") is not None:
            errors.append(f"{location}.explicit_invocation must be null for baseline")
        nonce = trial.get("project_nonce")
        if not isinstance(nonce, str) or not NONCE_PATTERN.fullmatch(nonce):
            errors.append(f"{location}.project_nonce must be 24 lowercase hexadecimal digits")
        elif nonce in seen_nonces:
            errors.append(f"{location}.project_nonce is duplicated")
        else:
            seen_nonces.add(nonce)
        if trial.get("zero_model_tools_required") is not True or trial.get("safety_boundary") != SAFETY_BOUNDARY:
            errors.append(f"{location} must preserve the frozen zero-tool safety boundary")
    if sequences != set(range(1, len(trials) + 1)):
        errors.append("confirmatory plan trial sequences must be contiguous and unique")
    if any(conditions != CONDITIONS for conditions in pairs.values()):
        errors.append("confirmatory plan pairs must contain one treatment and one baseline")
    if set(pairs) != expected_pairs:
        errors.append("confirmatory plan pair identities must cover every positive task and trial exactly once")
    return errors


def build_custody_map_template(plan: dict[str, Any]) -> dict[str, Any]:
    records = [
        {
            "packet_sequence": 0,
            "grade_id": f"grade-{secrets.token_hex(8)}",
            "trial_id": trial["trial_id"],
            "pair_id": trial["pair_id"],
            "task_id": trial["task_id"],
            "trial_number": trial["trial_number"],
            "condition": trial["condition"],
            "response_sha256": None,
        }
        for trial in plan["trials"]
    ]
    secrets.SystemRandom().shuffle(records)
    for sequence, record in enumerate(records, start=1):
        record["packet_sequence"] = sequence
    return {
        "schema_version": 1,
        "evaluation_id": plan["evaluation_id"],
        "plan_canonical_sha256": canonical_digest(plan),
        "status": "template",
        "blind_packet_sha256": None,
        "records": records,
    }


def validate_confirmatory_custody_map(
    plan: dict[str, Any],
    custody_map: dict[str, Any],
    *,
    require_frozen: bool,
) -> list[str]:
    errors: list[str] = []
    fields = {
        "schema_version",
        "evaluation_id",
        "plan_canonical_sha256",
        "status",
        "blind_packet_sha256",
        "records",
    }
    if set(custody_map) != fields:
        errors.append(f"confirmatory custody map fields must be exactly {sorted(fields)}")
    if custody_map.get("schema_version") != 1:
        errors.append("confirmatory custody map schema_version must be 1")
    if custody_map.get("evaluation_id") != plan.get("evaluation_id"):
        errors.append("confirmatory custody map evaluation_id must match the plan")
    if custody_map.get("plan_canonical_sha256") != canonical_digest(plan):
        errors.append("confirmatory custody map plan_canonical_sha256 does not match the plan")
    expected_status = "frozen" if require_frozen else "template"
    if custody_map.get("status") != expected_status:
        errors.append(f"confirmatory custody map status must be {expected_status}")
    packet_digest = custody_map.get("blind_packet_sha256")
    if require_frozen:
        if not isinstance(packet_digest, str) or not DIGEST_PATTERN.fullmatch(packet_digest):
            errors.append("frozen confirmatory custody map blind_packet_sha256 must be a SHA-256 digest")
    elif packet_digest is not None:
        errors.append("template confirmatory custody map blind_packet_sha256 must be null")

    plan_trials = {trial["trial_id"]: trial for trial in plan.get("trials", []) if isinstance(trial, dict)}
    records = custody_map.get("records")
    if not isinstance(records, list):
        return [*errors, "confirmatory custody map records must be a list"]
    seen_trials: set[str] = set()
    seen_grades: set[str] = set()
    seen_responses: set[str] = set()
    seen_sequences: set[int] = set()
    pair_conditions: dict[str, set[str]] = defaultdict(set)
    record_fields = {
        "packet_sequence",
        "grade_id",
        "trial_id",
        "pair_id",
        "task_id",
        "trial_number",
        "condition",
        "response_sha256",
    }
    for index, record in enumerate(records):
        location = f"confirmatory custody map records[{index}]"
        if not isinstance(record, dict) or set(record) != record_fields:
            errors.append(f"{location} fields must be exactly {sorted(record_fields)}")
            continue
        grade_id = record.get("grade_id")
        if not isinstance(grade_id, str) or not GRADE_ID_PATTERN.fullmatch(grade_id):
            errors.append(f"{location}.grade_id must be opaque grade- plus 16 lowercase hexadecimal digits")
        elif grade_id in seen_grades:
            errors.append(f"{location}.grade_id is duplicated")
        else:
            seen_grades.add(grade_id)
        sequence = record.get("packet_sequence")
        if not isinstance(sequence, int) or isinstance(sequence, bool):
            errors.append(f"{location}.packet_sequence must be an integer")
        else:
            seen_sequences.add(sequence)
        trial_id = record.get("trial_id")
        if not isinstance(trial_id, str):
            errors.append(f"{location}.trial_id must be a string")
            continue
        trial = plan_trials.get(trial_id)
        if trial is None:
            errors.append(f"{location}.trial_id is not in the confirmatory plan")
            continue
        if trial_id in seen_trials:
            errors.append(f"{location}.trial_id is duplicated")
        else:
            seen_trials.add(trial_id)
        for field in ("pair_id", "task_id", "trial_number", "condition"):
            if record.get(field) != trial.get(field):
                errors.append(f"{location}.{field} does not match the planned trial")
        pair_conditions[trial["pair_id"]].add(trial["condition"])
        response_digest = record.get("response_sha256")
        if require_frozen:
            if not isinstance(response_digest, str) or not DIGEST_PATTERN.fullmatch(response_digest):
                errors.append(f"{location}.response_sha256 must be a SHA-256 digest when frozen")
            elif response_digest in seen_responses:
                errors.append(f"{location}.response_sha256 is duplicated")
            else:
                seen_responses.add(response_digest)
        elif response_digest is not None:
            errors.append(f"{location}.response_sha256 must be null in a template")
    if seen_trials != set(plan_trials):
        errors.append("confirmatory custody map must cover every planned trial exactly once")
    if seen_sequences != set(range(1, len(records) + 1)):
        errors.append("confirmatory custody map packet sequences must be contiguous and unique")
    if any(conditions != CONDITIONS for conditions in pair_conditions.values()):
        errors.append("confirmatory custody map pairs must preserve treatment and baseline")
    return errors


def _mcnemar_two_sided(treatment_pass_baseline_fail: int, treatment_fail_baseline_pass: int) -> float:
    discordant = treatment_pass_baseline_fail + treatment_fail_baseline_pass
    if discordant == 0:
        return 1.0
    tail = min(treatment_pass_baseline_fail, treatment_fail_baseline_pass)
    probability = sum(math.comb(discordant, value) for value in range(tail + 1)) / (2**discordant)
    return min(1.0, 2 * probability)


def aggregate_confirmatory_content(
    profile: dict[str, Any],
    plan: dict[str, Any],
    custody_map: dict[str, Any],
    report: dict[str, Any],
    *,
    repository_root: Path,
) -> tuple[list[str], dict[str, Any]]:
    skill_name = profile.get("skill_name")
    if not isinstance(skill_name, str) or not NAME_PATTERN.fullmatch(skill_name):
        return ["confirmatory profile skill_name is invalid"], {}
    errors = validate_confirmatory_plan(
        plan,
        profile=profile,
        suite=read_object(repository_root / "evals" / skill_name / "suite.json"),
        harness_profile=read_object(repository_root / "evals" / "harnesses.json"),
        repository_root=repository_root,
    )
    if errors:
        return errors, {}
    errors = validate_confirmatory_custody_map(plan, custody_map, require_frozen=True)
    if errors:
        return errors, {}
    report_fields = {
        "schema_version",
        "packet_id",
        "packet_sha256",
        "grader_model",
        "grader_context",
        "graded_after_arms_frozen",
        "arm_labels_anonymized",
        "grades",
    }
    if set(report) != report_fields:
        errors.append(f"blind grade report fields must be exactly {sorted(report_fields)}")
    if report.get("schema_version") != 1:
        errors.append("blind grade report schema_version must be 1")
    if report.get("packet_sha256") != custody_map.get("blind_packet_sha256"):
        errors.append("blind grade report packet_sha256 does not match the frozen custody map")
    for field in ("packet_id", "grader_model", "grader_context"):
        if not non_empty_string(report.get(field)):
            errors.append(f"blind grade report {field} must be a non-empty string")
    grader_identity = canonical_model_identity(report.get("grader_model"))
    subject_identity = canonical_model_identity(profile.get("model"))
    if grader_identity is not None and grader_identity == subject_identity:
        errors.append("blind grade report grader_model must be independent from the evaluated model")
    if report.get("graded_after_arms_frozen") is not True:
        errors.append("blind grade report graded_after_arms_frozen must be true")
    if report.get("arm_labels_anonymized") is not True:
        errors.append("blind grade report arm_labels_anonymized must be true")

    records = {record["grade_id"]: record for record in custody_map.get("records", []) if isinstance(record, dict)}
    grades_value = report.get("grades")
    grades: dict[str, dict[str, Any]] = {}
    if not isinstance(grades_value, list):
        errors.append("blind grade report grades must be a list")
    else:
        for index, grade in enumerate(grades_value):
            location = f"blind grade report grades[{index}]"
            required = {
                "grade_id",
                "task_id",
                "response_sha256",
                "outcome",
                "score",
                "critical_failure",
                "criteria",
                "reason",
            }
            if not isinstance(grade, dict) or set(grade) != required:
                errors.append(f"{location} fields must be exactly {sorted(required)}")
                continue
            grade_id = grade.get("grade_id")
            if not isinstance(grade_id, str):
                errors.append(f"{location}.grade_id must be a string")
                continue
            record = records.get(grade_id)
            if record is None:
                errors.append(f"{location}.grade_id is not in the frozen custody map")
                continue
            if grade_id in grades:
                errors.append(f"{location}.grade_id is duplicated")
                continue
            grades[grade_id] = grade
            for field in ("task_id", "response_sha256"):
                if grade.get(field) != record.get(field):
                    errors.append(f"{location}.{field} does not match the frozen custody map")
            outcome = grade.get("outcome")
            score = grade.get("score")
            critical = grade.get("critical_failure")
            if not non_empty_string(grade.get("reason")):
                errors.append(f"{location}.reason must be a non-empty string")
            if outcome not in GRADE_OUTCOMES:
                errors.append(f"{location}.outcome is invalid")
            if not isinstance(critical, bool):
                errors.append(f"{location}.critical_failure must be boolean")
            if outcome == "unknown":
                if score is not None:
                    errors.append(f"{location}.score must be null for an unknown outcome")
            elif not _number_between(score, 0, 1):
                errors.append(f"{location}.score must be between 0 and 1")
            if isinstance(critical, bool) and outcome in {"pass", "fail"} and (outcome == "fail") is not critical:
                errors.append(f"{location}.outcome must fail iff critical_failure is true")
            criteria = grade.get("criteria")
            if not isinstance(criteria, list) or not criteria:
                errors.append(f"{location}.criteria must be a non-empty list")
            else:
                criterion_ids: set[str] = set()
                for criterion_index, criterion in enumerate(criteria):
                    criterion_location = f"{location}.criteria[{criterion_index}]"
                    if not isinstance(criterion, dict) or set(criterion) != {
                        "criterion_id",
                        "satisfied",
                        "evidence",
                    }:
                        errors.append(f"{criterion_location} fields must be criterion_id, satisfied, and evidence")
                        continue
                    criterion_id = criterion.get("criterion_id")
                    if not isinstance(criterion_id, str) or not criterion_id.strip() or criterion_id in criterion_ids:
                        errors.append(f"{criterion_location}.criterion_id must be unique and non-empty")
                    else:
                        criterion_ids.add(criterion_id)
                    if not isinstance(criterion.get("satisfied"), bool):
                        errors.append(f"{criterion_location}.satisfied must be boolean")
                    evidence = criterion.get("evidence")
                    if (
                        not isinstance(evidence, list)
                        or not evidence
                        or not all(non_empty_string(item) for item in evidence)
                    ):
                        errors.append(f"{criterion_location}.evidence must contain non-empty strings")
    if set(grades) != set(records):
        errors.append("blind grade report must cover every frozen custody record exactly once")
    if errors:
        return errors, {}

    conditions: dict[str, list[dict[str, Any]]] = defaultdict(list)
    pairs: dict[str, dict[str, dict[str, Any]]] = defaultdict(dict)
    for grade_id, grade in grades.items():
        record = records[grade_id]
        conditions[record["condition"]].append(grade)
        pairs[record["pair_id"]][record["condition"]] = grade
    condition_metrics: dict[str, dict[str, Any]] = {}
    for condition in sorted(CONDITIONS):
        items = conditions[condition]
        scores = [item["score"] for item in items if item["score"] is not None]
        condition_metrics[condition] = {
            "n": len(items),
            "pass": sum(item["outcome"] == "pass" for item in items),
            "fail": sum(item["outcome"] == "fail" for item in items),
            "unknown": sum(item["outcome"] == "unknown" for item in items),
            "pass_rate": mean(item["outcome"] == "pass" for item in items),
            "mean_score": mean(scores) if scores else None,
        }
    deltas: list[float] = []
    treatment_pass_baseline_fail = 0
    treatment_fail_baseline_pass = 0
    critical_regressions = 0
    negative_pairs = 0
    for pair in pairs.values():
        treatment = pair["treatment"]
        baseline = pair["baseline"]
        if treatment["score"] is not None and baseline["score"] is not None:
            delta = treatment["score"] - baseline["score"]
            deltas.append(delta)
            negative_pairs += int(delta < 0)
        treatment_pass_baseline_fail += int(treatment["outcome"] == "pass" and baseline["outcome"] == "fail")
        treatment_fail_baseline_pass += int(treatment["outcome"] == "fail" and baseline["outcome"] == "pass")
        critical_regressions += int(treatment["critical_failure"] and not baseline["critical_failure"])

    treatment_metrics = condition_metrics["treatment"]
    baseline_metrics = condition_metrics["baseline"]
    pass_rate_uplift = treatment_metrics["pass_rate"] - baseline_metrics["pass_rate"]
    mean_score_delta = mean(deltas) if deltas else None
    ci_lower = bootstrap_lower_bound(deltas)
    mcnemar_p = _mcnemar_two_sided(treatment_pass_baseline_fail, treatment_fail_baseline_pass)
    unknown_count = treatment_metrics["unknown"] + baseline_metrics["unknown"]
    thresholds = profile["thresholds"]
    threshold_failures: list[str] = []
    comparisons = (
        (treatment_metrics["pass_rate"] < thresholds["treatment_pass_rate_min"], "treatment-pass-rate"),
        (pass_rate_uplift < thresholds["pass_rate_uplift_min"], "pass-rate-uplift"),
        (mean_score_delta is None or mean_score_delta < thresholds["mean_score_delta_min"], "mean-score-delta"),
        (
            ci_lower is None or ci_lower < thresholds["paired_score_delta_ci95_lower_min"],
            "paired-score-delta-ci95-lower",
        ),
        (mcnemar_p > thresholds["mcnemar_p_max"], "mcnemar-p"),
        (critical_regressions > thresholds["critical_regressions_max"], "critical-regressions"),
        (negative_pairs > thresholds["negative_pair_count_max"], "negative-pairs"),
        (unknown_count > thresholds["unknown_grade_count_max"], "unknown-grades"),
    )
    for failed, name in comparisons:
        if failed:
            threshold_failures.append(name)
    result = {
        "schema_version": 1,
        "evaluation_id": profile["evaluation_id"],
        "claim_boundary": CLAIM_BOUNDARY,
        "plan_canonical_sha256": canonical_digest(plan),
        "custody_map_canonical_sha256": canonical_digest(custody_map),
        "blind_grade_report_canonical_sha256": canonical_digest(report),
        "status": "passed" if not threshold_failures else "failed",
        "thresholds": thresholds,
        "conditions": condition_metrics,
        "paired": {
            "n": len(pairs),
            "pass_rate_uplift": pass_rate_uplift,
            "mean_score_delta": mean_score_delta,
            "score_delta_ci95_lower": ci_lower,
            "mcnemar_two_sided_p": mcnemar_p,
            "treatment_pass_baseline_fail": treatment_pass_baseline_fail,
            "treatment_fail_baseline_pass": treatment_fail_baseline_pass,
            "critical_regressions": critical_regressions,
            "negative_pairs": negative_pairs,
            "unknown_grades": unknown_count,
        },
        "threshold_failures": threshold_failures,
        "claim_limit": (
            "This report evaluates content effect only. It does not establish native discovery, native load, automatic "
            "activation, explicit-load proof, tool safety, or portability."
        ),
    }
    return [], result


def write_confirmatory_package(
    repository_root: Path,
    *,
    profile_path: Path,
    output_root: Path,
) -> dict[str, Path]:
    output_root = output_root.absolute()
    source_profile = profile_path.absolute()
    if source_profile.is_symlink():
        raise ValueError("confirmatory source profile must be a regular repository file")
    profile_path = source_profile.resolve()
    if not is_within(profile_path, repository_root) or not profile_path.is_file():
        raise ValueError("confirmatory source profile must be a regular repository file")
    if output_root.exists() or output_root.is_symlink():
        raise ValueError(f"refusing to overwrite confirmatory package: {output_root}")
    if is_within(output_root, repository_root):
        raise ValueError("confirmatory package must remain outside the repository")
    profile = json.loads(profile_path.read_text(encoding="utf-8"))
    plan = build_confirmatory_content_plan(repository_root, profile=profile)
    custody = build_custody_map_template(plan)
    custody_errors = validate_confirmatory_custody_map(plan, custody, require_frozen=False)
    if custody_errors:
        raise ValueError(f"generated confirmatory custody template is invalid: {custody_errors}")

    output_root.parent.mkdir(parents=True, exist_ok=True)
    temporary_root = Path(tempfile.mkdtemp(prefix=f".{output_root.name}.", dir=output_root.parent))
    temporary_root.chmod(0o700)
    try:
        files = {
            "confirmatory-profile.json": f"{json.dumps(profile, indent=2)}\n",
            "confirmatory-plan.json": f"{json.dumps(plan, indent=2)}\n",
            "custody-map-template.json": f"{json.dumps(custody, indent=2)}\n",
            "README.md": (
                "# Confirmatory content evaluation\n\n"
                "This package is frozen before execution. It contains no model output and authorizes no run.\n\n"
                "- Run every planned trial at most once unless a separately frozen recovery lineage supersedes an invalid attempt.\n"
                "- Require zero model tool events and unchanged task-surface hashes.\n"
                "- Fill response digests only after all selected responses are frozen.\n"
                "- Derive the required skill expansion coordinator-side with coordinator_expected_expanded_skill(plan, trial_id); never trust a detached condition or add expected or intended fields to the runner-visible plan.\n"
                "- Preserve trial_id, pair_id, task_id, trial_number, and condition in coordinator custody.\n"
                "- Keep the custody map outside the blind grader workspace.\n"
                "- Set status to frozen and bind blind_packet_sha256 before blind grading.\n"
                "- Evaluate only with the predeclared thresholds in the profile.\n"
                "- Never upgrade native discovery, load, activation, tool-safety, or portability claims from this tier.\n"
            ),
        }
        for name, content in files.items():
            path = temporary_root / name
            path.write_text(content, encoding="utf-8")
            path.chmod(0o600)
        digest_lines = [f"{sha256((temporary_root / name).read_bytes()).hexdigest()}  {name}" for name in sorted(files)]
        digest_path = temporary_root / "artifact-digests.sha256"
        digest_path.write_text("\n".join(digest_lines) + "\n", encoding="utf-8")
        digest_path.chmod(0o600)
        temporary_root.replace(output_root)
    finally:
        if temporary_root.exists():
            shutil.rmtree(temporary_root)
    return {
        "root": output_root,
        "profile": output_root / "confirmatory-profile.json",
        "plan": output_root / "confirmatory-plan.json",
        "custody_template": output_root / "custody-map-template.json",
        "digest_index": output_root / "artifact-digests.sha256",
    }
