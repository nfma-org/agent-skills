#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
from hashlib import sha256
from pathlib import Path
from typing import cast

from skill_evals.aggregation import aggregate_skill_report
from skill_evals.antigravity_runner import DEFAULT_MODEL as DEFAULT_ANTIGRAVITY_MODEL
from skill_evals.antigravity_runner import run_antigravity, run_structured_output_preflight
from skill_evals.calibration import (
    validate_calibration_manifest_binding,
    validate_calibration_report,
    validate_calibration_set,
    write_calibration_set_template,
)
from skill_evals.content_canary import (
    stage_content_canary_bundle,
    validate_canary_bundle,
    validate_canary_responses,
)
from skill_evals.content_evaluation import (
    aggregate_confirmatory_content,
    validate_confirmatory_custody_map,
    validate_confirmatory_plan,
    write_confirmatory_package,
)
from skill_evals.evidence import validate_run_manifest
from skill_evals.grading import validate_external_key, validate_grade_report
from skill_evals.key_workflow import write_key_packet
from skill_evals.materialize import sync_suites
from skill_evals.planning import build_plan, write_external_plan
from skill_evals.validation import NAME_PATTERN, is_within, read_object, validate_registry

REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_REGISTRY = REPOSITORY_ROOT / "evals" / "registry.json"


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(description="Validate and report repository Agent Skill eval coverage")
    result.add_argument(
        "command",
        choices=(
            "aggregate",
            "aggregate-confirmatory-content",
            "antigravity-preflight",
            "antigravity-run",
            "init-canary",
            "init-calibration",
            "init-confirmatory-content",
            "init-key",
            "plan",
            "sync",
            "validate",
            "validate-calibration",
            "validate-canary",
            "validate-confirmatory-content",
            "validate-grades",
            "validate-key",
            "validate-run",
            "status",
        ),
    )
    result.add_argument("--registry", type=Path, default=DEFAULT_REGISTRY)
    result.add_argument("--require-production", action="store_true")
    result.add_argument("--json", action="store_true")
    result.add_argument("--skill", action="append", default=[])
    result.add_argument("--harness", action="append", default=[])
    result.add_argument("--activation-mode", choices=("automatic", "explicit"), default="automatic")
    result.add_argument("--output", type=Path)
    result.add_argument("--plan", type=Path)
    result.add_argument("--profile", type=Path)
    result.add_argument("--custody-map", type=Path)
    result.add_argument("--run-manifest", type=Path)
    result.add_argument("--key", type=Path)
    result.add_argument("--grade-report", type=Path)
    result.add_argument("--calibration-set", type=Path)
    result.add_argument("--calibration-report", type=Path)
    result.add_argument("--canary-bundle", type=Path)
    result.add_argument("--canary-manifest", type=Path)
    result.add_argument("--positive-prompt", type=Path)
    result.add_argument("--baseline-prompt", type=Path)
    result.add_argument("--near-miss-prompt", type=Path)
    result.add_argument("--positive-response", type=Path)
    result.add_argument("--baseline-response", type=Path)
    result.add_argument("--near-miss-response", type=Path)
    result.add_argument("--project-root", type=Path)
    result.add_argument("--state-root", type=Path)
    result.add_argument("--settings-file", type=Path)
    result.add_argument("--credential-file", type=Path)
    result.add_argument("--credential-keychain", type=Path)
    result.add_argument("--credential-keychain-account", default="antigravity")
    result.add_argument("--credential-keychain-service", default="gemini")
    result.add_argument("--prompt-file", type=Path)
    result.add_argument("--stdout", type=Path)
    result.add_argument("--stderr", type=Path)
    result.add_argument("--final-response", type=Path)
    result.add_argument("--run-metadata", type=Path)
    result.add_argument("--agy-runner", default="agy")
    result.add_argument("--model", default=DEFAULT_ANTIGRAVITY_MODEL)
    result.add_argument("--effort", default="high")
    result.add_argument("--timeout-seconds", type=int, default=300)
    result.add_argument("--installed-skill-bundle", type=Path)
    result.add_argument("--expected-expanded-skill")
    result.add_argument("--require-tool-free", action="store_true")
    return result


def main() -> int:
    args = parser().parse_args()
    if args.command in {"antigravity-preflight", "antigravity-run"}:
        required_paths = {
            "--project-root": args.project_root,
            "--state-root": args.state_root,
            "--stdout": args.stdout,
            "--stderr": args.stderr,
            "--final-response": args.final_response,
            "--run-metadata": args.run_metadata,
        }
        if args.command == "antigravity-run":
            required_paths["--prompt-file"] = args.prompt_file
        missing = [name for name, path in required_paths.items() if path is None]
        if missing:
            raise SystemExit(f"{args.command} requires {', '.join(missing)}")
        if (args.credential_file is None) == (args.credential_keychain is None):
            raise SystemExit(f"{args.command} requires exactly one --credential-file or --credential-keychain")
        common = {
            "project_root": cast(Path, args.project_root),
            "state_root": cast(Path, args.state_root),
            "credential_file": args.credential_file,
            "credential_keychain": args.credential_keychain,
            "credential_keychain_account": args.credential_keychain_account,
            "credential_keychain_service": args.credential_keychain_service,
            "stdout_path": cast(Path, args.stdout),
            "stderr_path": cast(Path, args.stderr),
            "final_response_path": cast(Path, args.final_response),
            "metadata_path": cast(Path, args.run_metadata),
            "repository_root": REPOSITORY_ROOT,
            "runner": args.agy_runner,
            "model": args.model,
            "effort": args.effort,
            "timeout_seconds": args.timeout_seconds,
            "settings_file": args.settings_file,
        }
        if args.command == "antigravity-preflight":
            result = run_structured_output_preflight(**common)
        else:
            prompt_path = cast(Path, args.prompt_file)
            result = run_antigravity(
                prompt=prompt_path.read_text(encoding="utf-8"),
                skill_bundle=args.installed_skill_bundle,
                expected_expanded_skill=args.expected_expanded_skill,
                require_tool_free=args.require_tool_free,
                **common,
            )
        for error in result.trace_errors:
            print(f"error: {error}")
        if result.valid:
            print(f"Antigravity structured run is valid: {result.conversation_id}")
        return int(not result.valid)
    if args.command == "init-canary":
        if len(args.skill) != 1 or args.canary_bundle is None or args.canary_manifest is None:
            raise SystemExit("init-canary requires exactly one --skill, --canary-bundle, and --canary-manifest")
        manifest = stage_content_canary_bundle(
            REPOSITORY_ROOT / "skills" / args.skill[0],
            args.canary_bundle,
            args.canary_manifest,
            REPOSITORY_ROOT,
        )
        print(
            f"staged content-canary bundle {manifest['instrumented_bundle_sha256']} at {args.canary_bundle.absolute()}"
        )
        return 0
    if args.command == "init-confirmatory-content":
        if args.profile is None or args.output is None:
            raise SystemExit("init-confirmatory-content requires --profile and --output")
        profile_path = args.profile.resolve()
        if not is_within(profile_path, REPOSITORY_ROOT):
            raise SystemExit("confirmatory source profiles must be inside the repository")
        try:
            paths = write_confirmatory_package(
                REPOSITORY_ROOT,
                profile_path=profile_path,
                output_root=args.output.resolve(),
            )
        except ValueError as error:
            raise SystemExit(str(error)) from error
        print(f"wrote unexecuted confirmatory content package to {paths['root']}")
        return 0
    if args.command in {"validate-confirmatory-content", "aggregate-confirmatory-content"}:
        required_paths = {
            "--profile": args.profile,
            "--plan": args.plan,
            "--custody-map": args.custody_map,
        }
        if args.command == "aggregate-confirmatory-content":
            required_paths["--grade-report"] = args.grade_report
            required_paths["--output"] = args.output
        missing = [name for name, path in required_paths.items() if path is None]
        if missing:
            raise SystemExit(f"{args.command} requires {', '.join(missing)}")
        profile_path = cast(Path, args.profile).resolve()
        plan_path = cast(Path, args.plan).resolve()
        custody_path = cast(Path, args.custody_map).resolve()
        if not is_within(profile_path, REPOSITORY_ROOT):
            raise SystemExit("confirmatory source profiles must be inside the repository")
        if is_within(plan_path, REPOSITORY_ROOT) or is_within(custody_path, REPOSITORY_ROOT):
            raise SystemExit("confirmatory plan and custody evidence must remain outside the repository")
        profile = read_object(profile_path)
        plan = read_object(plan_path)
        custody = read_object(custody_path)
        skill_name = profile.get("skill_name")
        if not isinstance(skill_name, str) or not NAME_PATTERN.fullmatch(skill_name):
            raise SystemExit("confirmatory profile skill_name is invalid")
        aggregate: dict[str, object] | None = None
        if args.command == "validate-confirmatory-content":
            errors = validate_confirmatory_plan(
                plan,
                profile=profile,
                suite=read_object(REPOSITORY_ROOT / "evals" / skill_name / "suite.json"),
                harness_profile=read_object(REPOSITORY_ROOT / "evals" / "harnesses.json"),
                repository_root=REPOSITORY_ROOT,
            )
            if not errors:
                errors.extend(validate_confirmatory_custody_map(plan, custody, require_frozen=False))
        else:
            report_path = cast(Path, args.grade_report).resolve()
            output_path = cast(Path, args.output).resolve()
            if is_within(report_path, REPOSITORY_ROOT) or is_within(output_path, REPOSITORY_ROOT):
                raise SystemExit("confirmatory grading and aggregate evidence must remain outside the repository")
            report = read_object(report_path)
            errors, aggregate = aggregate_confirmatory_content(
                profile, plan, custody, report, repository_root=REPOSITORY_ROOT
            )
            if not errors:
                if output_path.exists() or output_path.is_symlink():
                    raise SystemExit(f"refusing to overwrite aggregate output: {output_path}")
                output_path.parent.mkdir(parents=True, exist_ok=True)
                output_path.write_text(f"{json.dumps(aggregate, indent=2)}\n", encoding="utf-8")
                print(f"wrote {aggregate['status']} confirmatory aggregate to {output_path}")
        for error in errors:
            print(f"error: {error}")
        if not errors and args.command == "validate-confirmatory-content":
            print("confirmatory content plan and custody template are valid")
        if errors:
            return 1
        if aggregate is not None:
            return int(aggregate["status"] != "passed")
        return 0
    if args.command == "validate-canary":
        required_paths = {
            "--canary-bundle": args.canary_bundle,
            "--canary-manifest": args.canary_manifest,
            "--positive-prompt": args.positive_prompt,
            "--baseline-prompt": args.baseline_prompt,
            "--near-miss-prompt": args.near_miss_prompt,
            "--positive-response": args.positive_response,
            "--baseline-response": args.baseline_response,
            "--near-miss-response": args.near_miss_response,
        }
        missing = [name for name, path in required_paths.items() if path is None]
        if missing:
            raise SystemExit(f"validate-canary requires {', '.join(missing)}")
        canary_bundle = cast(Path, args.canary_bundle)
        canary_manifest = cast(Path, args.canary_manifest)
        positive_prompt = cast(Path, args.positive_prompt)
        baseline_prompt = cast(Path, args.baseline_prompt)
        near_miss_prompt = cast(Path, args.near_miss_prompt)
        positive_response = cast(Path, args.positive_response)
        baseline_response = cast(Path, args.baseline_response)
        near_miss_response = cast(Path, args.near_miss_response)
        manifest_path = canary_manifest.resolve()
        if is_within(manifest_path, REPOSITORY_ROOT):
            raise SystemExit("canary manifests must remain outside the repository")
        manifest = read_object(manifest_path)
        errors = validate_canary_bundle(manifest, canary_bundle)
        errors.extend(
            validate_canary_responses(
                manifest,
                positive_prompt=positive_prompt.read_text(encoding="utf-8"),
                baseline_prompt=baseline_prompt.read_text(encoding="utf-8"),
                near_miss_prompt=near_miss_prompt.read_text(encoding="utf-8"),
                positive_response=positive_response.read_text(encoding="utf-8"),
                baseline_response=baseline_response.read_text(encoding="utf-8"),
                near_miss_response=near_miss_response.read_text(encoding="utf-8"),
            )
        )
        for error in errors:
            print(f"error: {error}")
        if not errors:
            print("content-canary responses are valid")
        return int(bool(errors))
    if args.command == "init-calibration":
        if len(args.skill) != 1 or args.key is None or args.output is None:
            raise SystemExit("init-calibration requires exactly one --skill, --key, and --output")
        skill_name = args.skill[0]
        key_path = args.key.resolve()
        output_path = args.output.resolve()
        if is_within(key_path, REPOSITORY_ROOT) or is_within(output_path, REPOSITORY_ROOT):
            raise SystemExit("keys and calibration sets must remain outside the repository")
        suite_path = REPOSITORY_ROOT / "evals" / skill_name / "suite.json"
        suite = read_object(suite_path)
        key_manifest = read_object(suite_path.parent / "key-manifest.json")
        key = read_object(key_path)
        key_digest = sha256(key_path.read_bytes()).hexdigest()
        errors = validate_external_key(key, suite=suite, key_manifest=key_manifest)
        if key_manifest.get("key_sha256") != key_digest:
            errors.append("external key SHA-256 does not match the sealed key manifest")
        if errors:
            for error in errors:
                print(f"error: {error}")
            return 1
        written = write_calibration_set_template(
            suite,
            key,
            key_sha256=key_digest,
            output_path=output_path,
            repository_root=REPOSITORY_ROOT,
        )
        print(f"wrote unreviewed calibration set template to {written}")
        return 0
    if args.command == "plan":
        if args.output is None:
            raise SystemExit("plan requires --output")
        plan = build_plan(
            REPOSITORY_ROOT,
            skill_names=args.skill,
            harnesses=args.harness,
            activation_mode=args.activation_mode,
        )
        write_external_plan(plan, args.output.resolve(), REPOSITORY_ROOT)
        print(f"wrote {len(plan['trials'])} trials for {len(plan['suites'])} skills to {args.output.resolve()}")
        return 0
    if args.command == "init-key":
        if len(args.skill) != 1 or args.output is None:
            raise SystemExit("init-key requires exactly one --skill and --output")
        suite = read_object(REPOSITORY_ROOT / "evals" / args.skill[0] / "suite.json")
        key_path, review_path = write_key_packet(
            suite,
            output_path=args.output.resolve(),
            repository_root=REPOSITORY_ROOT,
        )
        print(f"wrote unsealed key template to {key_path} and review packet to {review_path}")
        return 0
    if args.command == "validate-run":
        if args.plan is None or args.run_manifest is None:
            raise SystemExit("validate-run requires --plan and --run-manifest")
        plan_path = args.plan.resolve()
        run_manifest_path = args.run_manifest.resolve()
        if is_within(plan_path, REPOSITORY_ROOT) or is_within(run_manifest_path, REPOSITORY_ROOT):
            raise SystemExit("run evidence must remain outside the repository")
        errors = validate_run_manifest(
            read_object(plan_path),
            read_object(run_manifest_path),
            evidence_root=run_manifest_path.parent,
            harness_profile=read_object(REPOSITORY_ROOT / "evals/harnesses.json"),
        )
        for error in errors:
            print(f"error: {error}")
        if not errors:
            print("run manifest is valid")
        return int(bool(errors))
    if args.command == "validate-calibration":
        if len(args.skill) != 1 or args.key is None:
            raise SystemExit("validate-calibration requires exactly one --skill and --key")
        if args.calibration_set is None or args.calibration_report is None:
            raise SystemExit("validate-calibration requires --calibration-set and --calibration-report")
        skill_name = args.skill[0]
        external_paths = [
            args.key.resolve(),
            args.calibration_set.resolve(),
            args.calibration_report.resolve(),
        ]
        if any(is_within(path, REPOSITORY_ROOT) for path in external_paths):
            raise SystemExit("keys and calibration evidence must remain outside the repository")
        suite_path = REPOSITORY_ROOT / "evals" / skill_name / "suite.json"
        suite = read_object(suite_path)
        key_manifest = read_object(suite_path.parent / "key-manifest.json")
        key_path, calibration_set_path, calibration_report_path = external_paths
        key = read_object(key_path)
        key_digest = sha256(key_path.read_bytes()).hexdigest()
        calibration_set = read_object(calibration_set_path)
        calibration_set_digest = sha256(calibration_set_path.read_bytes()).hexdigest()
        calibration_report = read_object(calibration_report_path)
        calibration_manifest = read_object(suite_path.parent / "calibration-manifest.json")
        calibration_report_digest = sha256(calibration_report_path.read_bytes()).hexdigest()
        errors = validate_external_key(key, suite=suite, key_manifest=key_manifest)
        if key_manifest.get("key_sha256") != key_digest:
            errors.append("external key SHA-256 does not match the sealed key manifest")
        errors.extend(
            validate_calibration_set(
                calibration_set,
                suite=suite,
                key=key,
                key_sha256=key_digest,
            )
        )
        report_errors, metrics = validate_calibration_report(
            calibration_set,
            calibration_report,
            key=key,
            key_sha256=key_digest,
            calibration_set_sha256=calibration_set_digest,
        )
        errors.extend(report_errors)
        errors.extend(
            validate_calibration_manifest_binding(
                calibration_manifest,
                calibration_set,
                metrics,
                key_sha256=key_digest,
                calibration_set_sha256=calibration_set_digest,
                calibration_report_sha256=calibration_report_digest,
            )
        )
        payload = {
            **metrics,
            "skill_name": skill_name,
            "reviewer": calibration_set.get("reviewer"),
            "reviewed_at": calibration_set.get("reviewed_at"),
            "key_sha256": key_digest,
            "calibration_set_sha256": calibration_set_digest,
            "calibration_report_sha256": calibration_report_digest,
            "errors": errors,
        }
        if errors:
            payload["status"] = "failed"
        if args.json:
            print(json.dumps(payload, indent=2, sort_keys=True))
        else:
            print(f"calibration status: {payload.get('status', 'failed')}")
            for error in errors:
                print(f"error: {error}")
            for failure in payload.get("threshold_failures", []):
                print(f"threshold failure: {failure}")
        return int(payload.get("status") != "passed")
    if args.command in {"aggregate", "validate-key", "validate-grades"}:
        if len(args.skill) != 1 or args.key is None:
            raise SystemExit(f"{args.command} requires exactly one --skill and --key")
        skill_name = args.skill[0]
        key_path = args.key.resolve()
        if is_within(key_path, REPOSITORY_ROOT):
            raise SystemExit("plaintext grader keys must remain outside the repository")
        suite_path = REPOSITORY_ROOT / "evals" / skill_name / "suite.json"
        key_manifest_path = suite_path.parent / "key-manifest.json"
        suite = read_object(suite_path)
        key_manifest = read_object(key_manifest_path)
        key_digest = sha256(key_path.read_bytes()).hexdigest()
        errors = validate_external_key(
            read_object(key_path),
            suite=suite,
            key_manifest=key_manifest,
        )
        if key_manifest.get("key_sha256") != key_digest:
            errors.append("external key SHA-256 does not match the sealed key manifest")
        if args.command in {"aggregate", "validate-grades"}:
            if args.plan is None or args.run_manifest is None or args.grade_report is None:
                raise SystemExit(f"{args.command} requires --plan, --run-manifest, and --grade-report")
            external_paths = [
                args.plan.resolve(),
                args.run_manifest.resolve(),
                args.grade_report.resolve(),
            ]
            if any(is_within(path, REPOSITORY_ROOT) for path in external_paths):
                raise SystemExit("run and grading evidence must remain outside the repository")
            plan = read_object(external_paths[0])
            run_manifest = read_object(external_paths[1])
            report = read_object(external_paths[2])
            errors.extend(
                validate_run_manifest(
                    plan,
                    run_manifest,
                    evidence_root=args.run_manifest.resolve().parent,
                    harness_profile=read_object(REPOSITORY_ROOT / "evals/harnesses.json"),
                )
            )
            errors.extend(
                validate_grade_report(
                    plan,
                    run_manifest,
                    report,
                    key_sha256=key_digest,
                )
            )
            if args.command == "aggregate" and not errors:
                if args.output is None:
                    raise SystemExit("aggregate requires --output")
                output_path = args.output.resolve()
                if is_within(output_path, REPOSITORY_ROOT):
                    raise SystemExit("aggregate output must remain outside the repository")
                if output_path.exists() or output_path.is_symlink():
                    raise SystemExit(f"refusing to overwrite aggregate output: {output_path}")
                aggregate = aggregate_skill_report(suite, plan, run_manifest, report)
                output_path.parent.mkdir(parents=True, exist_ok=True)
                output_path.write_text(f"{json.dumps(aggregate, indent=2)}\n", encoding="utf-8")
                print(f"wrote {aggregate['status']} aggregate report to {output_path}")
                return int(aggregate["status"] != "passed")
        for error in errors:
            print(f"error: {error}")
        if not errors:
            print(f"{args.command} inputs are valid")
        return int(bool(errors))
    if args.command == "sync":
        sync_suites(REPOSITORY_ROOT, write=True)
    errors, summary = validate_registry(
        REPOSITORY_ROOT,
        args.registry.resolve(),
        require_production=args.require_production,
    )
    if args.registry.resolve() == DEFAULT_REGISTRY.resolve():
        errors.extend(sync_suites(REPOSITORY_ROOT, write=False))
    payload = {
        "discovered": summary.discovered,
        "registered": summary.registered,
        "suites_present": summary.suites_present,
        "statuses": dict(sorted(summary.statuses.items())),
        "production_ready": not errors and summary.statuses.get("production", 0) == summary.discovered,
        "errors": errors,
    }
    if args.json:
        print(json.dumps(payload, indent=2, sort_keys=True))
    else:
        print(
            f"skills: {summary.registered}/{summary.discovered} registered; "
            f"suites: {summary.suites_present}; statuses: {dict(sorted(summary.statuses.items()))}"
        )
        for error in errors:
            print(f"error: {error}")
    if args.command == "status":
        return 0
    return int(bool(errors))


if __name__ == "__main__":
    raise SystemExit(main())
