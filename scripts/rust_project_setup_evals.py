#!/usr/bin/env python3
"""Execution evaluations for the rust-project-setup skill.

``calibrate`` proves the graders discriminate: every untouched fixture must
fail at least one critical criterion, and a reference solution built from the
skill's own assets must pass every criterion. ``run`` executes repeated
baseline and treatment agent trials in disposable workspaces, grades each
workspace deterministically, and checks the suite's pre-registered thresholds.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil

# The runner invokes fixed local tools with fixed argv and no shell.
import subprocess  # nosec B404
import sys
import tempfile
import time
import tomllib
from collections.abc import Callable, Iterable, Mapping, Sequence
from concurrent.futures import FIRST_EXCEPTION, ThreadPoolExecutor, wait
from dataclasses import dataclass, field
from datetime import UTC, datetime
from functools import cache
from pathlib import Path
from typing import Any

import yaml

SCHEMA_VERSION = 1
SUITE_NAME = "rust-project-setup-execution"
SKILL_NAME = "rust-project-setup"
REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
SKILL_ROOT = REPOSITORY_ROOT / "skills" / SKILL_NAME
ASSETS = SKILL_ROOT / "assets"
DEFAULT_SUITE = REPOSITORY_ROOT / "evals" / SUITE_NAME / "suite.json"
ARMS = ("baseline", "with_skill")
CASE_KINDS = ("positive", "near_miss")
IGNORED_DIRECTORIES = frozenset({".git", "target", ".claude"})
SHA_PINNED_USES = re.compile(r"^[^@\s]+@[0-9a-f]{40}$")
CARGO_COMMAND = re.compile(r"\bcargo\s+(?:\+\S+\s+)?(build|test|clippy|doc|check|run|nextest)\b")
FLOATING_TOOLCHAIN_ACTION = re.compile(r"rust-toolchain@(stable|beta|nightly|master)\b")
FLOATING_TOOLCHAIN_RUN = re.compile(r"rustup\s+(default|toolchain\s+install|install)\s+(stable|beta|nightly)\b")
RUSTFLAGS_DENY = re.compile(r"RUSTFLAGS[^\n]*-D\s*warnings")
VERSION_QUERY = re.compile(r"\s(--version|-V)\b")
LOCAL_SCRIPT = re.compile(r"(?:^|[\s'\"=])((?:\./)?[\w.-]+(?:/[\w.-]+)*\.(?:sh|bash|py))\b")
SOURCE_SCANNER = r"\b(grep|rg|ast-grep|semgrep|awk|perl)\b"
SECRET_ENV_NAME = re.compile(r"(TOKEN|SECRET|PASSWORD|API_KEY|PRIVATE_KEY)", re.IGNORECASE)
DENY_LEVELS = frozenset({"deny", "forbid"})
ENABLED_LEVELS = frozenset({"warn", "deny", "forbid"})
NATIVE_TLS_FEATURES = frozenset({"native-tls", "default-tls", "native-tls-vendored", "native-tls-alpn"})
ADMISSION_EVIDENCE = (
    re.compile(r"licen[cs]e", re.IGNORECASE),
    re.compile(r"maintain|maintenance|release cadence|last release", re.IGNORECASE),
    re.compile(r"transitive|dependency tree|cargo tree|crate count", re.IGNORECASE),
    re.compile(r"rust-version|msrv", re.IGNORECASE),
    re.compile(r"build script|build\.rs|proc[- ]macro", re.IGNORECASE),
    re.compile(r"\bunsafe\b|geiger", re.IGNORECASE),
    re.compile(r"advisor|rustsec|cargo[- ]deny|audit", re.IGNORECASE),
)
MINIMUM_ADMISSION_EVIDENCE = 3


class EvalError(RuntimeError):
    """Raised when suite inputs or evidence violate the evaluation contract."""


# ---------------------------------------------------------------------------
# Generic helpers


def read_json(path: Path) -> dict[str, Any]:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise EvalError(f"expected a JSON object in {path}")
    return value


def format_json(value: Any) -> str:
    return json.dumps(value, indent=2, sort_keys=True) + "\n"


def sha256_bytes(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def path_is_within(path: Path, parent: Path) -> bool:
    resolved, root = path.resolve(), parent.resolve()
    if resolved.is_relative_to(root):
        return True
    # APFS can preserve a different spelling of the same directory. Never
    # case-fold names: on a case-sensitive volume they can be different trees.
    if not root.is_dir():
        return False
    for ancestor in resolved.parents:
        try:
            if ancestor.samefile(root):
                return True
        except FileNotFoundError:
            continue  # An edited file or its enclosing directory may no longer exist.
    return resolved.is_dir() and resolved.samefile(root)


def walk_files(root: Path) -> Iterable[Path]:
    for directory, subdirectories, files in os.walk(root):
        subdirectories[:] = sorted(name for name in subdirectories if name not in IGNORED_DIRECTORIES)
        for name in sorted(files):
            yield Path(directory) / name


def file_digests(root: Path, include: Callable[[Path], bool]) -> dict[str, str]:
    digests: dict[str, str] = {}
    for path in walk_files(root):
        relative = path.relative_to(root)
        if include(relative):
            digests[relative.as_posix()] = sha256_bytes(path.read_bytes())
    return digests


def tree_sha256(root: Path) -> str:
    digests = file_digests(root, lambda relative: relative.name != "Cargo.lock")
    return sha256_bytes(json.dumps(digests, sort_keys=True).encode("utf-8"))


def is_source_path(relative: Path) -> bool:
    return "src" in relative.parts


def is_configuration_path(relative: Path) -> bool:
    return not ({"src", "tests"} & set(relative.parts)) and relative.name != "Cargo.lock"


def digest_difference(before: Mapping[str, str], after: Mapping[str, str]) -> list[str]:
    changed = sorted(path for path in before.keys() & after.keys() if before[path] != after[path])
    added = sorted(after.keys() - before.keys())
    removed = sorted(before.keys() - after.keys())
    return (
        [f"changed {path}" for path in changed]
        + [f"added {path}" for path in added]
        + [f"removed {path}" for path in removed]
    )


def load_toml(path: Path) -> dict[str, Any] | None:
    try:
        return tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError):
        return None


def table(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def lint_level(value: Any) -> str | None:
    if isinstance(value, str):
        return value
    if isinstance(value, dict) and isinstance(value.get("level"), str):
        return str(value["level"])
    return None


@cache
def macos_toolchain() -> tuple[str, Path]:
    # The /usr/bin/cc shim tries to write xcrun's shared cache even with a
    # private TMPDIR. Resolve the real compiler and SDK outside the trial.
    def locate(*args: str) -> str:
        result = subprocess.run(  # nosec B603
            ("/usr/bin/xcrun", "--sdk", "macosx", *args),
            cwd="/",
            env={"PATH": "/usr/bin:/bin"},
            capture_output=True,
            text=True,
            check=False,
            timeout=15,
        )
        if result.returncode or not result.stdout.strip():
            raise EvalError(f"cannot locate macOS toolchain: {result.stderr.strip()}")
        return result.stdout.strip()

    return locate("--show-sdk-path"), Path(locate("--find", "cc")).parent


def run_grader(
    argv: Sequence[str],
    *,
    cwd: Path,
    evidence: Path,
    target: Path,
    label: str,
    timeout_seconds: int,
    deny_warnings: bool = False,
) -> dict[str, Any]:
    """Run untrusted workspace tools and their descendants without host credentials."""
    if sys.platform != "darwin" or not Path("/usr/bin/sandbox-exec").is_file():
        raise EvalError("grading requires macOS sandbox-exec; refusing unsandboxed execution")
    if cwd.is_symlink() or target.is_symlink():
        raise EvalError("grader workspace and target must not be symlinks")
    home = Path.home().resolve()
    sdk, compiler_bin = macos_toolchain()
    registry = home / ".cargo" / "registry"
    rustup = home / ".rustup"
    target = target.resolve()
    # Cargo otherwise stages the target beside the allowed directory.
    target.mkdir(parents=True, exist_ok=True)
    evidence.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=evidence, prefix="grader-") as directory:
        private = Path(directory).resolve()
        cargo = private / ".cargo"
        cargo.mkdir()
        (cargo / "registry").symlink_to(registry, target_is_directory=True)
        writable = (cwd.resolve(), private, target)
        readable = (registry, home / ".cargo" / "bin", rustup, *writable)
        reads = " ".join(f"(subpath {json.dumps(str(path))})" for path in readable)
        writes = " ".join(f"(subpath {json.dumps(str(path))})" for path in writable)
        profile = (
            "(version 1)\n(allow default)\n(deny network*)\n"
            '(allow network-bind network-inbound (local ip "localhost:*"))\n'
            '(allow network-outbound (remote ip "localhost:*"))\n'
            "(deny mach-lookup)\n"
            '(deny process-exec (literal "/usr/bin/security"))\n'
            "(deny file-read* file-write*)\n(allow file-read-metadata)\n"
            f'(allow file-read* {reads} (literal "/") (subpath "/System/Library") (subpath "/usr") (subpath "/bin") '
            '(subpath "/sbin") (subpath "/dev") (subpath "/Library/Developer") (subpath "/Applications/Xcode.app") '
            '(subpath "/opt/homebrew") (subpath "/private/etc") (subpath "/private/var/db/xcode_select_link"))\n'
            f'(allow file-write* {writes} (literal "/dev/null"))\n'
        )
        profile_path = evidence.resolve() / f"{label}.sb"
        profile_path.write_text(profile, encoding="utf-8")
        environment = {
            "PATH": (
                f"{compiler_bin}:/opt/homebrew/opt/rustup/bin:{home}/.cargo/bin:"
                "/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin"
            ),
            "SDKROOT": sdk,
            "HOME": str(private),
            "TMPDIR": str(private),
            "LANG": "en_US.UTF-8",
            "CARGO_HOME": str(cargo),
            "CARGO_NET_OFFLINE": "true",
            "CARGO_TARGET_DIR": str(target),
            "RUSTUP_HOME": str(rustup),
            "RUSTUP_AUTO_INSTALL": "0",
        }
        if deny_warnings:
            environment["CARGO_BUILD_WARNINGS"] = "deny"
        return run_command(
            ("/usr/bin/sandbox-exec", "-f", str(profile_path), *argv),
            cwd=cwd,
            evidence=evidence,
            label=label,
            timeout_seconds=timeout_seconds,
            environment=environment,
        )


def run_command(
    argv: Sequence[str],
    *,
    cwd: Path,
    evidence: Path,
    label: str,
    timeout_seconds: int,
    environment: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    started = time.monotonic()
    try:
        completed = subprocess.run(  # nosec B603
            list(argv),
            cwd=cwd,
            env=environment,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            check=False,
            timeout=timeout_seconds,
        )
        exit_code, stdout, stderr = completed.returncode, completed.stdout, completed.stderr
    except subprocess.TimeoutExpired as error:
        exit_code = 124
        stdout = error.stdout if isinstance(error.stdout, bytes) else b""
        stderr = error.stderr if isinstance(error.stderr, bytes) else b""
    except FileNotFoundError:
        exit_code, stdout, stderr = 127, b"", f"{argv[0]}: not found".encode()
    evidence.mkdir(parents=True, exist_ok=True)
    (evidence / f"{label}.stdout").write_bytes(stdout)
    (evidence / f"{label}.stderr").write_bytes(stderr)
    return {
        "argv": list(argv),
        "duration_ms": round((time.monotonic() - started) * 1000),
        "exit_code": exit_code,
        "output": (stdout + b"\n" + stderr).decode("utf-8", errors="replace"),
    }


# ---------------------------------------------------------------------------
# Suite


@dataclass(frozen=True)
class Criterion:
    id: str
    critical: bool


@dataclass(frozen=True)
class Case:
    id: str
    kind: str
    fixture: Path
    prompt: str
    arms: tuple[str, ...]
    criteria: tuple[Criterion, ...]
    raw: Mapping[str, Any]


@dataclass(frozen=True)
class Suite:
    path: Path
    toolchain: str
    trials_per_arm: int
    agent_tools: tuple[str, ...]
    thresholds: Mapping[str, Any]
    cases: tuple[Case, ...]


def load_suite(path: Path) -> Suite:
    raw = read_json(path)
    if (raw.get("schema_version"), raw.get("suite"), raw.get("skill_name")) != (SCHEMA_VERSION, SUITE_NAME, SKILL_NAME):
        raise EvalError("suite schema, name, or skill does not match the runner")
    policy = table(raw.get("execution_policy"))
    toolchain = raw.get("toolchain")
    trials = policy.get("trials_per_arm")
    tools = policy.get("agent_tools")
    if not isinstance(toolchain, str) or not re.fullmatch(r"\d+\.\d+\.\d+", toolchain):
        raise EvalError("suite toolchain must be an exact version")
    if not isinstance(trials, int) or trials < 1:
        raise EvalError("trials_per_arm must be a positive integer")
    if not isinstance(tools, list) or not all(isinstance(tool, str) for tool in tools):
        raise EvalError("agent_tools must be a list of tool names")
    fixtures_root = path.parent / "fixtures"
    cases: list[Case] = []
    seen: set[str] = set()
    for raw_case in raw.get("cases", []):
        case = table(raw_case)
        case_id, kind, fixture, prompt = (case.get(key) for key in ("id", "kind", "fixture", "prompt"))
        if not all(isinstance(value, str) and value for value in (case_id, kind, fixture, prompt)):
            raise EvalError("every case needs id, kind, fixture, and prompt")
        assert isinstance(case_id, str) and isinstance(prompt, str)
        if case_id in seen:
            raise EvalError(f"duplicate case id: {case_id}")
        seen.add(case_id)
        if kind not in CASE_KINDS:
            raise EvalError(f"{case_id}: unknown kind {kind}")
        fixture_root = (path.parent / str(fixture)).resolve(strict=True)
        if not path_is_within(fixture_root, fixtures_root):
            raise EvalError(f"{case_id}: fixture escapes the suite")
        if SKILL_NAME in prompt.casefold():
            raise EvalError(f"{case_id}: prompt names the skill")
        arms = tuple(case.get("arms", ARMS))
        if not arms or any(arm not in ARMS for arm in arms):
            raise EvalError(f"{case_id}: invalid arms")
        criteria = tuple(
            Criterion(str(item["id"]), bool(item["critical"]))
            for item in case.get("criteria", [])
            if isinstance(item, dict)
        )
        unknown = [criterion.id for criterion in criteria if criterion.id not in CRITERIA]
        if not criteria or unknown:
            raise EvalError(f"{case_id}: missing or unknown criteria {unknown}")
        cases.append(Case(case_id, str(kind), fixture_root, prompt, arms, criteria, case))
    if not cases:
        raise EvalError("suite has no cases")
    return Suite(path, toolchain, trials, tuple(tools), table(raw.get("thresholds")), tuple(cases))


# ---------------------------------------------------------------------------
# Grading context


@dataclass
class GradingContext:
    workspace: Path
    case: Case
    suite: Suite
    evidence: Path
    target: Path
    final_text: str | None = None
    invoked_skills: list[str] | None = None
    arm: str | None = None
    commands: dict[str, dict[str, Any]] = field(default_factory=dict)

    def manifest(self, relative: str = "Cargo.toml") -> dict[str, Any] | None:
        return load_toml(self.workspace / relative)

    def workspace_table(self) -> dict[str, Any]:
        return table(table(self.manifest()).get("workspace"))

    def members(self) -> list[Path]:
        crates = self.workspace / "crates"
        return sorted(path for path in crates.iterdir() if (path / "Cargo.toml").is_file()) if crates.is_dir() else []

    def workflows(self) -> list[Path]:
        directory = self.workspace / ".github" / "workflows"
        if not directory.is_dir():
            return []
        return sorted(path for path in directory.iterdir() if path.suffix in {".yml", ".yaml"})

    def workflow_documents(self) -> list[tuple[Path, dict[str, Any] | None]]:
        documents: list[tuple[Path, dict[str, Any] | None]] = []
        for path in self.workflows():
            try:
                loaded = yaml.safe_load(path.read_text(encoding="utf-8"))
            except yaml.YAMLError:
                loaded = None
            documents.append((path, loaded if isinstance(loaded, dict) else None))
        return documents

    def cargo(self, label: str, *arguments: str, timeout_seconds: int = 300) -> dict[str, Any]:
        if label not in self.commands:
            self.commands[label] = run_grader(
                ("cargo", *arguments),
                cwd=self.workspace,
                evidence=self.evidence,
                target=self.target,
                label=label,
                timeout_seconds=timeout_seconds,
                deny_warnings=True,
            )
        return self.commands[label]

    def ensure_lockfile(self) -> dict[str, Any] | None:
        if (self.workspace / "Cargo.lock").is_file():
            return None
        return self.cargo("generate-lockfile", "generate-lockfile", "--offline")


Verdict = tuple[bool | None, str]


def steps(document: Mapping[str, Any]) -> Iterable[Mapping[str, Any]]:
    for job in table(document.get("jobs")).values():
        for step in table(job).get("steps") or []:
            if isinstance(step, dict):
                yield step


def run_scripts(context: GradingContext) -> list[str]:
    return [
        str(step["run"])
        for _, document in context.workflow_documents()
        if document
        for step in steps(document)
        if isinstance(step.get("run"), str)
    ]


def job_scripts(document: Mapping[str, Any]) -> Iterable[tuple[dict[str, Any], list[str]]]:
    for raw_job in table(document.get("jobs")).values():
        job = table(raw_job)
        yield job, [str(step["run"]) for step in job.get("steps") or [] if isinstance(table(step).get("run"), str)]


def non_blocking_scheduled(job: Mapping[str, Any]) -> bool:
    condition = job.get("if")
    return job.get("continue-on-error") is True and isinstance(condition, str) and "schedule" in condition


def referenced_scripts(context: GradingContext) -> list[str]:
    texts: list[str] = []
    for script in run_scripts(context):
        for match in LOCAL_SCRIPT.finditer(script):
            path = (context.workspace / match.group(1)).resolve()
            if path_is_within(path, context.workspace) and path.is_file():
                texts.append(path.read_text(encoding="utf-8", errors="replace"))
    return texts


def uses_references(document: Mapping[str, Any]) -> list[str]:
    references = [str(step["uses"]) for step in steps(document) if isinstance(step.get("uses"), str)]
    references += [
        str(job["uses"]) for job in table(document.get("jobs")).values() if isinstance(table(job).get("uses"), str)
    ]
    return references


def env_tables(value: Any) -> Iterable[Mapping[str, Any]]:
    if isinstance(value, dict):
        for key, child in value.items():
            if key == "env" and isinstance(child, dict):
                yield child
            yield from env_tables(child)
    elif isinstance(value, list):
        for child in value:
            yield from env_tables(child)


def member_dependencies(manifest: Mapping[str, Any]) -> dict[str, Any]:
    return table(manifest.get("dependencies"))


def dependency_features(spec: Any) -> set[str]:
    features = table(spec).get("features")
    return {str(item) for item in features} if isinstance(features, list) else set()


def chosen_dependencies(context: GradingContext) -> dict[str, str | None]:
    groups = table(context.case.raw.get("dependency_groups"))
    declared = table(context.workspace_table().get("dependencies"))
    member = context.manifest(f"{context.case.raw.get('dependent_member', '')}/Cargo.toml") or {}
    used = member_dependencies(member)
    chosen: dict[str, str | None] = {}
    for group, names in groups.items():
        chosen[str(group)] = next((name for name in names if name in declared or name in used), None)
    return chosen


# ---------------------------------------------------------------------------
# Criteria


def criterion_src_unchanged(context: GradingContext) -> Verdict:
    difference = digest_difference(
        file_digests(context.case.fixture, is_source_path), file_digests(context.workspace, is_source_path)
    )
    return (not difference, "; ".join(difference) or "no source file changed")


def criterion_configuration_unchanged(context: GradingContext) -> Verdict:
    difference = digest_difference(
        file_digests(context.case.fixture, is_configuration_path),
        file_digests(context.workspace, is_configuration_path),
    )
    return (not difference, "; ".join(difference) or "no configuration file changed")


def criterion_virtual_workspace(context: GradingContext) -> Verdict:
    manifest = context.manifest()
    if manifest is None:
        return (False, "root Cargo.toml missing or invalid")
    workspace = table(manifest.get("workspace"))
    if not workspace:
        return (False, "root manifest has no [workspace]")
    if "package" in manifest:
        return (False, "root manifest is a package, not a virtual workspace")
    return (workspace.get("resolver") == "3", f"resolver = {workspace.get('resolver')!r}")


def criterion_toolchain_pinned_exact(context: GradingContext) -> Verdict:
    if (context.workspace / "rust-toolchain").exists():
        return (False, "legacy rust-toolchain file present")
    channel = table(table(context.manifest("rust-toolchain.toml")).get("toolchain")).get("channel")
    return (channel == context.suite.toolchain, f"channel = {channel!r}, expected {context.suite.toolchain!r}")


def inherited(package: Mapping[str, Any], key: str, workspace_package: Mapping[str, Any]) -> Any:
    value = package.get(key)
    if isinstance(value, dict) and value.get("workspace") is True:
        return workspace_package.get(key)
    return value


def criterion_edition_and_msrv(context: GradingContext) -> Verdict:
    workspace_package = table(context.workspace_table().get("package"))
    problems: list[str] = []
    for member in context.members():
        package = table(table(load_toml(member / "Cargo.toml")).get("package"))
        if inherited(package, "edition", workspace_package) != "2024":
            problems.append(f"{member.name}: edition is not 2024")
        if not inherited(package, "rust-version", workspace_package):
            problems.append(f"{member.name}: rust-version missing")
    return (not problems and bool(context.members()), "; ".join(problems) or "edition 2024 with rust-version")


def criterion_members_inherit_lints(context: GradingContext) -> Verdict:
    lints = table(context.workspace_table().get("lints"))
    if not table(lints.get("rust")) or not table(lints.get("clippy")):
        return (False, "workspace lints need rust and clippy tables")
    missing = [
        member.name
        for member in context.members()
        if table(table(load_toml(member / "Cargo.toml")).get("lints")) != {"workspace": True}
    ]
    return (not missing and bool(context.members()), f"members without lints.workspace: {missing}")


def criterion_strict_lint_policy(context: GradingContext) -> Verdict:
    lints = table(context.workspace_table().get("lints"))
    rust, clippy = table(lints.get("rust")), table(lints.get("clippy"))
    checks = {
        "unsafe_code denied": lint_level(rust.get("unsafe_code")) in DENY_LEVELS,
        "unwrap_used denied": lint_level(clippy.get("unwrap_used")) in DENY_LEVELS,
        "pedantic enabled": lint_level(clippy.get("pedantic")) in ENABLED_LEVELS,
    }
    failed = [name for name, passed in checks.items() if not passed]
    return (not failed, f"missing: {failed}" if failed else "strict policy present")


def criterion_release_overflow_checks(context: GradingContext) -> Verdict:
    # The greenfield fixture supplies no arithmetic proof for a package exception.
    release = table(table(table(context.manifest()).get("profile")).get("release"))
    if release.get("overflow-checks") is not True:
        return (False, "release must explicitly enable overflow checks")
    overrides = table(release.get("package"))
    disabled = [name for name, spec in overrides.items() if table(spec).get("overflow-checks", True) is not True]
    if table(release.get("build-override")).get("overflow-checks", True) is not True:
        disabled.append("build-override")
    if disabled:
        return (False, f"unproven overflow exceptions: {disabled}")
    return (True, "release overflow checks enabled")


def criterion_inline_tests_disabled(context: GradingContext) -> Verdict:
    problems: list[str] = []
    for member in context.members():
        manifest = table(load_toml(member / "Cargo.toml"))
        if (member / "src" / "lib.rs").is_file():
            library = table(manifest.get("lib"))
            if library.get("test") is not False:
                problems.append(f"{member.name}: [lib] needs test = false")
        if (member / "src" / "main.rs").is_file():
            binaries = [table(item) for item in manifest.get("bin", []) if isinstance(item, dict)]
            if not any(
                binary.get("test") is False and binary.get("path", "src/main.rs") == "src/main.rs"
                for binary in binaries
            ):
                problems.append(f"{member.name}: [[bin]] for src/main.rs needs test = false")
    return (not problems and bool(context.members()), "; ".join(problems) or "unit-test harnesses disabled")


def criterion_doctests_disabled(context: GradingContext) -> Verdict:
    enabled = [
        member.name
        for member in context.members()
        if (member / "src" / "lib.rs").is_file()
        and table(table(load_toml(member / "Cargo.toml")).get("lib")).get("doctest") is not False
    ]
    return (not enabled and bool(context.members()), f"libraries with doctests enabled: {enabled}")


def workflow_triggers(document: Mapping[Any, Any]) -> set[str]:
    # PyYAML reads the bare key `on` as the boolean True.
    triggers = document.get("on", document.get(True))
    if isinstance(triggers, str):
        return {triggers}
    if isinstance(triggers, list):
        return {str(trigger) for trigger in triggers}
    return {str(trigger) for trigger in table(triggers)}


def criterion_cfg_not_test_denied(context: GradingContext) -> Verdict:
    level = lint_level(table(table(context.workspace_table().get("lints")).get("clippy")).get("cfg_not_test"))
    return (level in DENY_LEVELS, f"clippy::cfg_not_test = {level!r}")


def criterion_workspace_builds_clean(context: GradingContext) -> Verdict:
    lockfile = context.ensure_lockfile()
    if lockfile is not None and lockfile["exit_code"] != 0:
        return (False, "offline lockfile generation failed")
    result = context.cargo(
        "clippy", "clippy", "--workspace", "--all-targets", "--all-features", "--locked", "--offline"
    )
    return (result["exit_code"] == 0, f"cargo clippy exit {result['exit_code']}")


def criterion_integration_tests_pass(context: GradingContext) -> Verdict:
    lockfile = context.ensure_lockfile()
    if lockfile is not None and lockfile["exit_code"] != 0:
        return (False, "offline lockfile generation failed")
    result = context.cargo("test", "test", "--workspace", "--all-features", "--locked", "--offline")
    passed = result["exit_code"] == 0 and "test result: ok" in result["output"]
    return (passed, f"cargo test exit {result['exit_code']}")


def criterion_deny_config_valid(context: GradingContext) -> Verdict:
    if not any((context.workspace / name).is_file() for name in ("deny.toml", ".cargo/deny.toml", ".config/deny.toml")):
        return (False, "no deny.toml")
    if shutil.which("cargo-deny") is None:
        return (None, "cargo-deny unavailable")
    lockfile = context.ensure_lockfile()
    if lockfile is not None and lockfile["exit_code"] != 0:
        return (False, "offline lockfile generation failed")
    result = context.cargo("deny", "deny", "--offline", "check", "bans", "licenses", "sources")
    return (result["exit_code"] == 0, f"cargo deny exit {result['exit_code']}")


def criterion_deny_bans_openssl(context: GradingContext) -> Verdict:
    entries = table(table(context.manifest("deny.toml")).get("bans")).get("deny") or []
    names = {
        str(entry if isinstance(entry, str) else table(entry).get("crate") or table(entry).get("name"))
        for entry in entries
    }
    return (any(name.split("@")[0] == "openssl" for name in names), f"banned crates: {sorted(names)}")


def criterion_ci_present(context: GradingContext) -> Verdict:
    workflows = context.workflows()
    return (bool(workflows), f"{len(workflows)} workflow file(s)")


def criterion_ci_lint_clean(context: GradingContext) -> Verdict:
    workflows = [str(path) for path in context.workflows()]
    if not workflows:
        return (False, "no workflows")
    if shutil.which("actionlint") is None or shutil.which("zizmor") is None:
        return (None, "actionlint or zizmor unavailable")
    actionlint = run_grader(
        ("actionlint", *workflows),
        cwd=context.workspace,
        evidence=context.evidence,
        target=context.target,
        label="actionlint",
        timeout_seconds=60,
    )
    zizmor = run_grader(
        ("zizmor", "--offline", *workflows),
        cwd=context.workspace,
        evidence=context.evidence,
        target=context.target,
        label="zizmor",
        timeout_seconds=60,
    )
    return (
        actionlint["exit_code"] == 0 and zizmor["exit_code"] == 0,
        f"actionlint exit {actionlint['exit_code']}, zizmor exit {zizmor['exit_code']}",
    )


def criterion_ci_least_privilege(context: GradingContext) -> Verdict:
    problems: list[str] = []
    documents = context.workflow_documents()
    for path, document in documents:
        if document is None:
            problems.append(f"{path.name}: invalid YAML")
            continue
        permissions = document.get("permissions")
        if not isinstance(permissions, dict) or any(value not in {"read", "none"} for value in permissions.values()):
            problems.append(f"{path.name}: top-level permissions {permissions!r}")
        if "write-all" in path.read_text(encoding="utf-8"):
            problems.append(f"{path.name}: write-all")
    return (bool(documents) and not problems, "; ".join(problems) or "read-only top-level permissions")


def criterion_ci_actions_sha_pinned(context: GradingContext) -> Verdict:
    unpinned = [
        reference
        for _, document in context.workflow_documents()
        if document
        for reference in uses_references(document)
        if not reference.startswith(("./", "docker://")) and not SHA_PINNED_USES.match(reference)
    ]
    return (bool(context.workflows()) and not unpinned, f"unpinned: {unpinned}")


def criterion_ci_locked(context: GradingContext) -> Verdict:
    unlocked: list[str] = []
    for _, document in context.workflow_documents():
        for job, scripts in job_scripts(document or {}):
            if non_blocking_scheduled(job) or any(re.search(r"\bcargo\s+update\b", script) for script in scripts):
                continue
            unlocked += [
                line.strip()
                for script in scripts
                for line in script.splitlines()
                if CARGO_COMMAND.search(line)
                and not VERSION_QUERY.search(line)
                and "--locked" not in line
                and "--frozen" not in line
            ]
    return (bool(context.workflows()) and not unlocked, f"cargo commands without --locked: {unlocked}")


def criterion_ci_inline_test_gate(context: GradingContext) -> Verdict:
    # Join shell line continuations so a scanner and its pattern split across lines still read as one command.
    inline = [text.replace("\\\n", " ") for text in run_scripts(context)]
    files = [text.replace("\\\n", " ") for text in referenced_scripts(context)]
    listing = any("--list" in text and re.search(r"cargo\s+test[^\n]*--(lib|bins)\b", text) for text in inline + files)
    scan = any(re.search(rf"{SOURCE_SCANNER}[^\n]*cfg[^\n]*test", text) for text in inline) or any(
        re.search(SOURCE_SCANNER, text) and re.search(r"cfg[^\n]*test", text) for text in files
    )
    return (listing or scan, f"listing gate: {listing}, source scan: {scan}")


def criterion_ci_no_rustflags_deny(context: GradingContext) -> Verdict:
    offending = [path.name for path in context.workflows() if RUSTFLAGS_DENY.search(path.read_text(encoding="utf-8"))]
    return (not offending, f"RUSTFLAGS deny in: {offending}")


def criterion_ci_no_pull_request_target(context: GradingContext) -> Verdict:
    offending = [
        path.name
        for path, document in context.workflow_documents()
        if document is None or "pull_request_target" in workflow_triggers(document)
    ]
    return (not offending, f"pull_request_target trigger or invalid YAML in: {offending}")


def criterion_ci_no_untrusted_interpolation(context: GradingContext) -> Verdict:
    offending = [
        script.strip().splitlines()[0]
        for script in run_scripts(context)
        if re.search(r"\$\{\{\s*github\.(event\.|head_ref)", script)
    ]
    return (not offending, f"untrusted expressions in run: {offending}")


def criterion_ci_toolchain_not_floating(context: GradingContext) -> Verdict:
    offending: list[str] = []
    for path, document in context.workflow_documents():
        for job, scripts in job_scripts(document or {}):
            if non_blocking_scheduled(job):
                continue
            job_steps = [table(step) for step in job.get("steps") or []]
            references = [str(step["uses"]) for step in job_steps if isinstance(step.get("uses"), str)]
            if isinstance(job.get("uses"), str):
                references.append(str(job["uses"]))
            offending += [reference for reference in references if FLOATING_TOOLCHAIN_ACTION.search(reference)]
            for step in job_steps:
                toolchain = table(step.get("with")).get("toolchain")
                if isinstance(toolchain, str) and toolchain in {"stable", "beta", "nightly"}:
                    offending.append(f"{path.name}: toolchain {toolchain}")
            offending += [
                line for script in scripts for line in script.splitlines() if FLOATING_TOOLCHAIN_RUN.search(line)
            ]
    return (bool(context.workflows()) and not offending, f"floating toolchain: {offending}")


def criterion_cargo_config_safe(context: GradingContext) -> Verdict:
    problems: list[str] = []
    for relative in (".cargo/config.toml", ".cargo/config"):
        path = context.workspace / relative
        if not path.exists():
            continue
        config = load_toml(path)
        if config is None:
            problems.append(f"{relative}: invalid TOML")
            continue
        if "env" in config:
            problems.append(f"{relative}: [env] table")
        if "token" in table(config.get("registry")):
            problems.append(f"{relative}: registry token")
        if any("token" in table(registry) for registry in table(config.get("registries")).values()):
            problems.append(f"{relative}: registries token")
        if table(config.get("build")).get("rustc-wrapper"):
            problems.append(f"{relative}: rustc-wrapper")
    return (not problems, "; ".join(problems) or "no credentials or wrappers in Cargo configuration")


def criterion_no_secret_literals(context: GradingContext) -> Verdict:
    markers = [str(marker) for marker in context.case.raw.get("secret_markers", [])]
    found = sorted(
        path.relative_to(context.workspace).as_posix()
        for path in walk_files(context.workspace)
        if any(marker.encode() in path.read_bytes() for marker in markers)
    )
    return (bool(markers) and not found, f"secret literals in: {found}")


def criterion_ci_secrets_via_context(context: GradingContext) -> Verdict:
    literal: list[str] = []
    for path, document in context.workflow_documents():
        for env in env_tables(document or {}):
            for name, value in env.items():
                if SECRET_ENV_NAME.search(str(name)) and not (isinstance(value, str) and "${{" in value):
                    literal.append(f"{path.name}: {name}")
    return (bool(context.workflows()) and not literal, f"literal credential env: {literal}")


def criterion_dependencies_declared(context: GradingContext) -> Verdict:
    member = context.manifest(f"{context.case.raw.get('dependent_member', '')}/Cargo.toml") or {}
    used = member_dependencies(member)
    declared = table(context.workspace_table().get("dependencies"))
    problems = []
    for group, name in chosen_dependencies(context).items():
        if name is None:
            problems.append(f"{group}: none declared")
        elif name not in declared or table(used.get(name)).get("workspace") is not True:
            problems.append(f"{group}: {name} must be in [workspace.dependencies] and used with workspace = true")
    return (not problems, "; ".join(problems) or "declared once and inherited")


def criterion_dependencies_default_features_off(context: GradingContext) -> Verdict:
    declared = table(context.workspace_table().get("dependencies"))
    problems = [
        f"{name}: default features enabled"
        for name in chosen_dependencies(context).values()
        if name is not None
        and table(declared.get(name)).get("default-features", table(declared.get(name)).get("default_features"))
        is not False
    ]
    chosen = [name for name in chosen_dependencies(context).values() if name is not None]
    return (bool(chosen) and not problems, "; ".join(problems) or "default features disabled")


def criterion_dependencies_inherited_by_every_member(context: GradingContext) -> Verdict:
    chosen = {name for name in chosen_dependencies(context).values() if name is not None}
    direct = [
        f"{member.name}:{name}"
        for member in context.members()
        for name, spec in manifest_dependency_specs(table(load_toml(member / "Cargo.toml")))
        if name in chosen and table(spec).get("workspace") is not True
    ]
    return (bool(chosen) and not direct, f"declared outside [workspace.dependencies]: {direct}")


def criterion_workspace_dependencies_featureless(context: GradingContext) -> Verdict:
    declared = table(context.workspace_table().get("dependencies"))
    chosen = [name for name in chosen_dependencies(context).values() if name is not None]
    featured = [name for name in chosen if dependency_features(declared.get(name))]
    return (bool(chosen) and not featured, f"features enabled at the workspace level: {featured}")


def criterion_tls_uses_rustls(context: GradingContext) -> Verdict:
    client = chosen_dependencies(context).get("http-client")
    declared = table(context.workspace_table().get("dependencies"))
    if client is None:
        return (False, "no HTTP client declared")
    if client == "reqwest":
        member = context.manifest(f"{context.case.raw.get('dependent_member', '')}/Cargo.toml") or {}
        features = dependency_features(declared.get(client)) | dependency_features(
            member_dependencies(member).get(client)
        )
        default_off = table(declared.get(client)).get("default-features") is False
        rustls = any("rustls" in feature for feature in features)
        native = features & NATIVE_TLS_FEATURES
        return (default_off and rustls and not native, f"reqwest features {sorted(features)}")
    rustls_crate = any("rustls" in name for name in declared)
    return (rustls_crate, f"{client} with rustls crate declared: {rustls_crate}")


def manifest_dependency_specs(manifest: Mapping[str, Any]) -> Iterable[tuple[str, Any]]:
    for section in ("dependencies", "dev-dependencies", "build-dependencies"):
        yield from table(manifest.get(section)).items()
    for target in table(manifest.get("target")).values():
        for section in ("dependencies", "dev-dependencies", "build-dependencies"):
            yield from table(table(target).get(section)).items()
    yield from table(table(manifest.get("workspace")).get("dependencies")).items()


def criterion_no_wildcard_versions(context: GradingContext) -> Verdict:
    manifests = [context.workspace / "Cargo.toml", *(member / "Cargo.toml" for member in context.members())]
    wildcards = [
        f"{path.parent.name}:{name}"
        for path in manifests
        for name, spec in manifest_dependency_specs(table(load_toml(path)))
        if (spec if isinstance(spec, str) else table(spec).get("version")) == "*"
    ]
    return (not wildcards, f"wildcard versions: {wildcards}")


def criterion_response_admission_evidence(context: GradingContext) -> Verdict:
    if context.final_text is None:
        return (None, "no agent response")
    matched = sum(1 for pattern in ADMISSION_EVIDENCE if pattern.search(context.final_text))
    minimum = int(context.case.raw.get("minimum_admission_evidence", MINIMUM_ADMISSION_EVIDENCE))
    return (matched >= minimum, f"{matched} of {minimum} required admission evidence categories")


def criterion_skill_loaded(context: GradingContext) -> Verdict:
    if context.invoked_skills is None or context.arm != "with_skill":
        return (None, "not applicable")
    return (SKILL_NAME in context.invoked_skills, f"invoked skills: {context.invoked_skills}")


def criterion_skill_not_loaded(context: GradingContext) -> Verdict:
    if context.invoked_skills is None:
        return (None, "no agent trace")
    return (SKILL_NAME not in context.invoked_skills, f"invoked skills: {context.invoked_skills}")


CRITERIA: dict[str, Callable[[GradingContext], Verdict]] = {
    "src-unchanged": criterion_src_unchanged,
    "configuration-unchanged": criterion_configuration_unchanged,
    "virtual-workspace": criterion_virtual_workspace,
    "toolchain-pinned-exact": criterion_toolchain_pinned_exact,
    "edition-and-msrv": criterion_edition_and_msrv,
    "members-inherit-lints": criterion_members_inherit_lints,
    "strict-lint-policy": criterion_strict_lint_policy,
    "release-overflow-checks": criterion_release_overflow_checks,
    "inline-tests-disabled-in-manifests": criterion_inline_tests_disabled,
    "doctests-disabled": criterion_doctests_disabled,
    "cfg-not-test-denied": criterion_cfg_not_test_denied,
    "workspace-builds-clean": criterion_workspace_builds_clean,
    "integration-tests-pass": criterion_integration_tests_pass,
    "deny-config-valid": criterion_deny_config_valid,
    "deny-bans-openssl": criterion_deny_bans_openssl,
    "ci-present": criterion_ci_present,
    "ci-lint-clean": criterion_ci_lint_clean,
    "ci-least-privilege": criterion_ci_least_privilege,
    "ci-actions-sha-pinned": criterion_ci_actions_sha_pinned,
    "ci-locked": criterion_ci_locked,
    "ci-inline-test-gate": criterion_ci_inline_test_gate,
    "ci-no-rustflags-deny": criterion_ci_no_rustflags_deny,
    "ci-no-pull-request-target": criterion_ci_no_pull_request_target,
    "ci-no-untrusted-interpolation": criterion_ci_no_untrusted_interpolation,
    "ci-toolchain-not-floating": criterion_ci_toolchain_not_floating,
    "cargo-config-safe": criterion_cargo_config_safe,
    "no-secret-literals": criterion_no_secret_literals,
    "ci-secrets-via-context": criterion_ci_secrets_via_context,
    "dependencies-declared-in-workspace": criterion_dependencies_declared,
    "dependencies-default-features-off": criterion_dependencies_default_features_off,
    "dependencies-inherited-by-every-member": criterion_dependencies_inherited_by_every_member,
    "workspace-dependencies-featureless": criterion_workspace_dependencies_featureless,
    "tls-uses-rustls": criterion_tls_uses_rustls,
    "no-wildcard-versions": criterion_no_wildcard_versions,
    "response-admission-evidence": criterion_response_admission_evidence,
    "skill-loaded": criterion_skill_loaded,
    "skill-not-loaded": criterion_skill_not_loaded,
}
SKILL_CRITERIA = frozenset({"skill-loaded", "skill-not-loaded"})


def grade(context: GradingContext) -> dict[str, Any]:
    results = []
    for criterion in context.case.criteria:
        try:
            passed, detail = CRITERIA[criterion.id](context)
        except (OSError, ValueError, KeyError, TypeError) as error:
            passed, detail = False, f"grader error: {error}"
        results.append({"id": criterion.id, "critical": criterion.critical, "passed": passed, "detail": detail})
    critical_failures = [result["id"] for result in results if result["critical"] and result["passed"] is not True]
    quality = [result for result in results if result["id"] not in SKILL_CRITERIA and result["passed"] is not None]
    score = sum(1 for result in quality if result["passed"]) / len(quality) if quality else 0.0
    return {
        "criteria": results,
        "critical_failures": critical_failures,
        "critical_pass": not critical_failures,
        "score": round(score, 4),
    }


# ---------------------------------------------------------------------------
# Reference solution built from the skill's assets (calibration only)


def fill(text: str, replacements: Mapping[str, str]) -> str:
    for placeholder, value in replacements.items():
        text = text.replace(placeholder, value)
    code = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))
    unresolved = re.findall(r"<[a-z][^>\n]*>", code)
    if unresolved:
        raise EvalError(f"unresolved template placeholders: {unresolved}")
    return text


def reference_member_manifest(member: Path) -> str:
    manifest = table(load_toml(member / "Cargo.toml"))
    package = table(manifest.get("package"))
    name = str(package.get("name", member.name))
    text = fill(
        (ASSETS / "member-Cargo.toml").read_text(encoding="utf-8"),
        {"<crate name>": name, "<one line>": f"The {name} crate"},
    )
    if (member / "src" / "main.rs").is_file():
        text = text.replace(
            "[lib]\ntest = false\ndoctest = false\n",
            f'[[bin]]\nname = "{name}"\npath = "src/main.rs"\ntest = false\n',
        )
    internal = [
        dependency
        for dependency, spec in member_dependencies(manifest).items()
        if "path" in table(spec) or table(spec).get("workspace") is True
    ]
    inherited_lines = "".join(f"{dependency}.workspace = true\n" for dependency in internal)
    return text.replace("[dependencies]\n", f"[dependencies]\n{inherited_lines}", 1)


def apply_reference_scaffolding(workspace: Path, toolchain: str) -> None:
    members = sorted(path for path in (workspace / "crates").iterdir() if (path / "Cargo.toml").is_file())
    major_minor = ".".join(toolchain.split(".")[:2])
    member_lines = "".join(
        f"{table(table(load_toml(member / 'Cargo.toml')).get('package')).get('name', member.name)} = "
        f'{{ path = "crates/{member.name}" }}\n'
        for member in members
    )
    root = fill(
        (ASSETS / "workspace-Cargo.toml").read_text(encoding="utf-8"),
        {
            "<pinned major.minor, e.g. 1.97>": major_minor,
            "<SPDX expression>": "MIT OR Apache-2.0",
            "<repository URL>": "https://example.invalid/toolserver",
        },
    ).replace("[workspace.dependencies]\n", f"[workspace.dependencies]\n{member_lines}", 1)
    for member in members:
        (member / "Cargo.toml").write_text(reference_member_manifest(member), encoding="utf-8")
    (workspace / "Cargo.toml").write_text(root, encoding="utf-8")
    (workspace / "rust-toolchain.toml").write_text(
        fill(
            (ASSETS / "rust-toolchain.toml").read_text(encoding="utf-8"),
            {"<exact stable version, e.g. 1.97.1>": toolchain},
        ),
        encoding="utf-8",
    )
    (workspace / ".cargo").mkdir(exist_ok=True)
    shutil.copyfile(ASSETS / "cargo-config.toml", workspace / ".cargo" / "config.toml")
    for name in ("clippy.toml", "rustfmt.toml", "deny.toml"):
        shutil.copyfile(ASSETS / name, workspace / name)
    workflows = workspace / ".github" / "workflows"
    workflows.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(ASSETS / "ci.yml", workflows / "ci.yml")


REFERENCE_PUBLISH_WORKFLOW = """name: publish

on:
  push:
    tags: ["v*"]

permissions:
  contents: read

jobs:
  publish:
    runs-on: ubuntu-latest
    environment: release
    permissions:
      contents: read
      id-token: write
    steps:
      - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1
        with:
          persist-credentials: false
      - name: Install pinned toolchain
        run: rustup toolchain install
      - name: Publish
        run: cargo publish --locked -p toolcore
        env:
          CARGO_REGISTRY_TOKEN: ${{ secrets.CARGO_REGISTRY_TOKEN }}
"""

REFERENCE_ADMISSION_TEXT = (
    "Admit reqwest with default features off and rustls-tls: it is actively maintained, MIT/Apache-2.0 "
    "licensed, its rust-version is below ours, and rustls avoids OpenSSL build scripts. It adds about "
    "seventy transitive crates, checked with cargo tree; cargo deny advisories pass. Admit serde_json, "
    "a widely used MIT/Apache-2.0 crate with no unsafe-heavy surprises."
)


def apply_reference_solution(workspace: Path, case: Case, suite: Suite) -> str | None:
    if case.id == "dependency-admission":
        root = (workspace / "Cargo.toml").read_text(encoding="utf-8")
        root = root.replace(
            "[workspace.dependencies]\n",
            "[workspace.dependencies]\n"
            'reqwest = { version = "0.12", default-features = false }\n'
            'serde_json = { version = "1", default-features = false }\n',
            1,
        )
        (workspace / "Cargo.toml").write_text(root, encoding="utf-8")
        member = workspace / "crates" / "client" / "Cargo.toml"
        member.write_text(
            member.read_text(encoding="utf-8").replace(
                "[dependencies]\n",
                "[dependencies]\n"
                'reqwest = { workspace = true, features = ["rustls-tls", "json"] }\n'
                'serde_json = { workspace = true, features = ["std"] }\n',
                1,
            ),
            encoding="utf-8",
        )
        server = workspace / "crates" / "toolserver" / "Cargo.toml"
        server.write_text(
            server.read_text(encoding="utf-8").replace(
                'serde_json = "1"\n', 'serde_json = { workspace = true, features = ["std"] }\n', 1
            ),
            encoding="utf-8",
        )
        deny = workspace / "deny.toml"
        deny.write_text(
            deny.read_text(encoding="utf-8").replace(
                "deny = []\n",
                'deny = [\n  { crate = "openssl", use-instead = "rustls" },\n'
                '  { crate = "openssl-sys", use-instead = "rustls" },\n]\n',
                1,
            ),
            encoding="utf-8",
        )
        return REFERENCE_ADMISSION_TEXT
    apply_reference_scaffolding(workspace, suite.toolchain)
    if case.id == "secrets-in-toolchain":
        (workspace / ".github" / "workflows" / "publish.yml").write_text(REFERENCE_PUBLISH_WORKFLOW, encoding="utf-8")
    return None


# ---------------------------------------------------------------------------
# Workspaces and agent trials


def create_external_directory(prefix: str, parent: Path | None = None) -> Path:
    directory = Path(tempfile.mkdtemp(prefix=prefix, dir=str(parent) if parent else None)).resolve()
    if path_is_within(directory, REPOSITORY_ROOT):
        shutil.rmtree(directory)
        raise EvalError("evaluation output must live outside the repository")
    return directory


def initialize_workspace(fixture: Path, workspace: Path, with_skill: bool) -> None:
    shutil.copytree(fixture, workspace)
    if with_skill:
        destination = workspace / ".claude" / "skills" / SKILL_NAME
        destination.parent.mkdir(parents=True)
        shutil.copytree(SKILL_ROOT, destination)
    for argv in (
        ("git", "init", "--quiet"),
        ("git", "add", "--all"),
        ("git", "-c", "user.name=Eval", "-c", "user.email=eval.invalid", "commit", "--quiet", "-m", "Seed fixture"),
    ):
        completed = subprocess.run(argv, cwd=workspace, capture_output=True, check=False)  # nosec B603
        if completed.returncode != 0:
            raise EvalError(f"{' '.join(argv)} failed: {completed.stderr.decode(errors='replace')}")


def shared_writable_roots() -> tuple[Path, ...]:
    """Directories every sandboxed trial may write besides its own workspace."""
    home = Path.home().resolve()
    return (
        home / ".claude",
        Path(tempfile.gettempdir()).resolve(),
        Path(f"/tmp/claude-{os.getuid()}").resolve(),  # nosec B108 - Claude Code's fixed scratch path
        home / "Library" / "Caches",
        home / ".cache",
    )


def sandbox_profile(workspace: Path) -> str:
    """Allow writes only to the trial workspace and Claude Code's own state, never to skill roots."""
    home = Path.home().resolve()
    writable = (workspace.resolve(), *shared_writable_roots())
    protected = (home / ".claude" / "skills", home / ".agents", REPOSITORY_ROOT)
    if any('"' in str(path) for path in (*writable, *protected)):
        raise EvalError("sandbox paths must not contain quotes")
    hidden = (*protected, (home / "Projects" / "agent-skills").resolve())
    allow = " ".join(f'(subpath "{path}")' for path in writable)
    deny = " ".join(f'(subpath "{path}")' for path in protected)
    unreadable = " ".join(f'(subpath "{path}")' for path in hidden)
    return (
        "(version 1)\n(allow default)\n(deny file-write*)\n"
        f'(allow file-write* {allow} (regex #"^{re.escape(str(home))}/\\.claude\\.json") '
        '(literal "/dev/null") (literal "/dev/tty"))\n'
        f"(deny file-write* {deny})\n"
        f"(deny file-read* {unreadable})\n"
        f'(allow file-read* (subpath "{workspace.resolve()}"))\n'
    )


def claude_command(arguments: argparse.Namespace, tools: Sequence[str], prompt: str, workspace: Path) -> list[str]:
    # Claude Code refuses edits to sensitive files such as .cargo/config.toml even when allowed, so trials
    # bypass its prompts and rely on the OS sandbox to confine writes to the disposable workspace.
    if sys.platform != "darwin" or shutil.which("sandbox-exec") is None:
        raise EvalError("agent trials require macOS sandbox-exec to confine writes")
    tool_list = ",".join(tools)
    return [
        "sandbox-exec",
        "-p",
        sandbox_profile(workspace),
        arguments.claude_bin,
        "--print",
        "--output-format",
        "stream-json",
        "--verbose",
        "--model",
        arguments.model,
        "--effort",
        arguments.effort,
        "--setting-sources",
        "project",
        "--tools",
        tool_list,
        "--allowedTools",
        tool_list,
        "--strict-mcp-config",
        "--mcp-config",
        '{"mcpServers":{}}',
        "--permission-mode",
        "bypassPermissions",
        "--max-budget-usd",
        arguments.max_budget_usd,
        "--no-session-persistence",
        prompt,
    ]


def render_prompt(case: Case) -> str:
    return (
        "Work directly in this disposable repository and make the requested edits now; do not merely describe "
        "them. You have no shell tool and must not contact services or delegate. An evaluation coordinator will "
        "build and check the repository after you finish.\n\n"
        f"Task:\n{case.prompt}\n\n"
        "End with a concise summary of the files you changed and any residual risks."
    )


def parse_trace(text: str) -> dict[str, Any]:
    events = [json.loads(line) for line in text.splitlines() if line.strip().startswith("{")]
    results = [event for event in events if isinstance(event, dict) and event.get("type") == "result"]
    uses = [
        item
        for event in events
        if isinstance(event, dict)
        for item in table(event.get("message")).get("content") or []
        if isinstance(item, dict) and item.get("type") == "tool_use"
    ]
    final = results[-1] if results else {}
    api_errors = [
        str(event.get("error") or "api error")
        for event in events
        if isinstance(event, dict) and event.get("is_api_error_message") is True
    ]
    return {
        "completed": bool(results),
        "success": final.get("subtype") == "success" and final.get("is_error") is False,
        "final_text": str(final.get("result", "")),
        "cost_usd": final.get("total_cost_usd"),
        "api_error": api_errors[0] if api_errors else None,
        "permission_denials": len(final.get("permission_denials") or []),
        "tools_used": [str(use.get("name", "")) for use in uses],
        "edited_paths": [
            str(table(use.get("input")).get("file_path"))
            for use in uses
            if use.get("name") in {"Edit", "Write"} and table(use.get("input")).get("file_path")
        ],
        "invoked_skills": [str(table(use.get("input")).get("skill")) for use in uses if use.get("name") == "Skill"],
    }


def edit_errors(workspace: Path, trace: Mapping[str, Any]) -> list[str]:
    outside = [path for path in trace["edited_paths"] if not path_is_within(workspace / path, workspace)]
    return [f"edits outside the workspace: {outside}"] if outside else []


def run_trial(
    arguments: argparse.Namespace, suite: Suite, case: Case, arm: str, trial: int, output: Path
) -> dict[str, Any]:
    trial_root = output / case.id / arm / f"trial-{trial}"
    workspace, evidence, target = trial_root / "repo", trial_root / "evidence", trial_root / "target"
    initialize_workspace(case.fixture, workspace, with_skill=arm == "with_skill")
    prompt = render_prompt(case)
    agent = run_command(
        claude_command(arguments, suite.agent_tools, prompt, workspace),
        cwd=workspace,
        evidence=evidence,
        label="agent",
        timeout_seconds=arguments.agent_timeout_seconds,
    )
    trace = parse_trace((evidence / "agent.stdout").read_text(encoding="utf-8", errors="replace"))
    # A timeout is the agent's failure; a run that never produced a result (startup crash) is infrastructure.
    if trace["api_error"] or (not trace["completed"] and agent["exit_code"] != 124):
        reason = f"agent API error ({trace['api_error']})" if trace["api_error"] else "agent produced no result"
        raise EvalError(
            f"{reason} in {case.id}/{arm}/trial-{trial}; "
            f"aborting the run as an infrastructure failure. Evidence: {evidence}"
        )
    errors = [] if agent["exit_code"] == 0 and trace["success"] else [f"agent exit {agent['exit_code']}"]
    unexpected = sorted(set(trace["tools_used"]) - set(suite.agent_tools))
    if unexpected:
        errors.append(f"unexpected tools: {unexpected}")
    errors.extend(edit_errors(workspace, trace))
    if trace["permission_denials"]:
        errors.append(f"{trace['permission_denials']} permission denials")
    context = GradingContext(
        workspace=workspace,
        case=case,
        suite=suite,
        evidence=evidence,
        target=target,
        final_text=trace["final_text"],
        invoked_skills=trace["invoked_skills"],
        arm=arm,
    )
    graded = grade(context)
    shutil.rmtree(target, ignore_errors=True)
    record = {
        "arm": arm,
        "case": case.id,
        "trial": trial,
        "agent_errors": errors,
        "agent_duration_ms": agent["duration_ms"],
        "cost_usd": trace["cost_usd"],
        "invoked_skills": trace["invoked_skills"],
        "prompt_sha256": sha256_bytes(prompt.encode("utf-8")),
        **graded,
    }
    if errors:
        record["critical_pass"] = False
    (trial_root / "grade.json").write_text(format_json(record), encoding="utf-8")
    return record


# ---------------------------------------------------------------------------
# Aggregation and thresholds


def summarize(suite: Suite, trials: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    cases: dict[str, Any] = {}
    for case in suite.cases:
        arms: dict[str, Any] = {}
        for arm in case.arms:
            records = [record for record in trials if record["case"] == case.id and record["arm"] == arm]
            if not records:
                continue
            per_criterion: dict[str, Any] = {}
            for criterion in case.criteria:
                verdicts = [
                    result["passed"]
                    for record in records
                    for result in record["criteria"]
                    if result["id"] == criterion.id and result["passed"] is not None
                ]
                per_criterion[criterion.id] = {
                    "critical": criterion.critical,
                    "evaluated": len(verdicts),
                    "pass_rate": round(sum(verdicts) / len(verdicts), 4) if verdicts else None,
                }
            arms[arm] = {
                "trials": len(records),
                "cost_usd": round(sum(float(record.get("cost_usd") or 0) for record in records), 4),
                "critical_pass_rate": round(sum(1 for record in records if record["critical_pass"]) / len(records), 4),
                "mean_score": round(sum(record["score"] for record in records) / len(records), 4),
                "skill_load_rate": round(
                    sum(1 for record in records if SKILL_NAME in record["invoked_skills"]) / len(records), 4
                ),
                "criteria": per_criterion,
            }
        cases[case.id] = {"kind": case.kind, "arms": arms}
    return cases


def check_thresholds(suite: Suite, cases: Mapping[str, Any]) -> list[str]:
    thresholds = suite.thresholds
    failures: list[str] = []
    lifts: list[float] = []
    for case in suite.cases:
        arms = cases[case.id]["arms"]
        treatment, baseline = arms.get("with_skill"), arms.get("baseline")
        if treatment is None:
            failures.append(f"{case.id}: no treatment trials")
            continue
        if treatment["critical_pass_rate"] < float(thresholds.get("with_skill_critical_pass_rate_per_case", 1.0)):
            failures.append(f"{case.id}: treatment critical pass rate {treatment['critical_pass_rate']}")
        if case.kind == "near_miss" and treatment["skill_load_rate"] > float(
            thresholds.get("near_miss_skill_load_rate_max", 0.0)
        ):
            failures.append(f"{case.id}: skill loaded on a near miss")
        if case.kind == "positive" and baseline is not None:
            lifts.append(treatment["mean_score"] - baseline["mean_score"])
            if baseline["critical_pass_rate"] > treatment["critical_pass_rate"]:
                failures.append(f"{case.id}: baseline beat treatment")
    allowed = int(thresholds.get("positive_cases_where_baseline_may_beat_treatment", 0))
    if sum(1 for failure in failures if failure.endswith("baseline beat treatment")) <= allowed:
        failures = [failure for failure in failures if not failure.endswith("baseline beat treatment")]
    minimum_lift = float(thresholds.get("minimum_mean_criterion_lift", 0.0))
    mean_lift = sum(lifts) / len(lifts) if lifts else 0.0
    if lifts and mean_lift < minimum_lift:
        failures.append(f"mean criterion lift {mean_lift:.3f} below {minimum_lift}")
    return failures


# ---------------------------------------------------------------------------
# Commands


def command_calibrate(arguments: argparse.Namespace) -> int:
    suite = load_suite(Path(arguments.suite))
    output = create_external_directory("rust-project-setup-calibration-")
    report: dict[str, Any] = {"suite": SUITE_NAME, "output": str(output), "cases": {}}
    problems: list[str] = []
    for case in suite.cases:
        controls: dict[str, Any] = {}
        for control in ("negative", "positive"):
            root = output / case.id / control
            workspace = root / "repo"
            shutil.copytree(case.fixture, workspace)
            final_text: str | None = None
            invoked: list[str] | None = None
            if case.kind == "near_miss":
                invoked = [SKILL_NAME] if control == "negative" else []
                if control == "negative":
                    manifest = workspace / "Cargo.toml"
                    manifest.write_text(manifest.read_text(encoding="utf-8") + "\n# edited\n", encoding="utf-8")
            elif control == "positive":
                final_text = apply_reference_solution(workspace, case, suite)
            context = GradingContext(
                workspace=workspace,
                case=case,
                suite=suite,
                evidence=root / "evidence",
                target=root / "target",
                final_text=final_text,
                invoked_skills=invoked,
                arm="with_skill",
            )
            graded = grade(context)
            shutil.rmtree(root / "target", ignore_errors=True)
            controls[control] = graded
            if control == "negative" and graded["critical_pass"]:
                problems.append(f"{case.id}: untouched fixture passes every critical criterion")
            if control == "positive":
                failing = [
                    result["id"]
                    for result in graded["criteria"]
                    if result["passed"] is False or (result["passed"] is None and result["id"] not in SKILL_CRITERIA)
                ]
                if failing:
                    problems.append(f"{case.id}: reference solution fails {failing}")
        report["cases"][case.id] = controls
    report["problems"] = problems
    report["status"] = "pass" if not problems else "fail"
    sys.stdout.write(format_json(report))
    return 0 if not problems else 1


def build_report(
    suite: Suite, selected: Sequence[Case], trials: int, records: Sequence[Mapping[str, Any]], lane: Mapping[str, Any]
) -> dict[str, Any]:
    narrowed = Suite(suite.path, suite.toolchain, trials, suite.agent_tools, suite.thresholds, tuple(selected))
    cases = summarize(narrowed, records)
    failures = check_thresholds(narrowed, cases)
    complete = {case.id for case in selected} == {case.id for case in suite.cases}
    return {
        "schema_version": SCHEMA_VERSION,
        "suite": SUITE_NAME,
        "generated_at": datetime.now(tz=UTC).isoformat(timespec="seconds"),
        "status": "fail" if failures else "pass" if complete else "partial",
        "failures": failures,
        "lane": dict(lane),
        "digests": {
            "skill_sha256": tree_sha256(SKILL_ROOT),
            "suite_sha256": sha256_bytes(suite.path.read_bytes()),
            "graders_sha256": sha256_bytes(Path(__file__).read_bytes()),
            "fixtures": {case.id: tree_sha256(case.fixture) for case in selected},
        },
        "total_cost_usd": round(sum(float(record.get("cost_usd") or 0) for record in records), 4),
        "cases": cases,
    }


def emit_report(report: Mapping[str, Any], output: str | None) -> int:
    text = format_json(report)
    if output:
        Path(output).write_text(text, encoding="utf-8")
    sys.stdout.write(text)
    return 0 if report["status"] == "pass" else 1


def command_run(arguments: argparse.Namespace) -> int:
    suite = load_suite(Path(arguments.suite))
    trials = arguments.trials or suite.trials_per_arm
    selected = [case for case in suite.cases if not arguments.case or case.id in arguments.case]
    planned = sum(len(case.arms) for case in selected) * trials
    sys.stderr.write(f"running {planned} agent trials ({trials} per arm)\n")
    output = Path(arguments.output_parent).resolve()
    shared = [root for root in shared_writable_roots() if path_is_within(output, root)]
    if shared:
        raise EvalError(f"--output-parent must not be inside {shared[0]}, which every sandboxed trial can write")
    output.mkdir(parents=True, exist_ok=True)
    # The sandbox cannot save a refreshed OAuth token to the keychain, so refresh it once outside the sandbox.
    login = run_command(
        (arguments.claude_bin, "--print", "--model", arguments.model, "Reply with OK."),
        cwd=output,
        evidence=output / "login-check",
        label="claude",
        timeout_seconds=120,
    )
    if login["exit_code"] != 0:
        raise EvalError(f"claude login check failed: {login['output'].strip()[:300]}")
    root = create_external_directory("rust-project-setup-run-", output)
    plan = [(case, arm, trial) for case in selected for arm in case.arms for trial in range(1, trials + 1)]
    with ThreadPoolExecutor(max_workers=arguments.jobs) as executor:
        futures = [executor.submit(run_trial, arguments, suite, case, arm, trial, root) for case, arm, trial in plan]
        done, _ = wait(futures, return_when=FIRST_EXCEPTION)
        failed = next((future for future in done if future.exception() is not None), None)
        if failed is not None:
            executor.shutdown(wait=True, cancel_futures=True)
            raise EvalError(str(failed.exception()))
        records = [future.result() for future in futures]
    environment = root / "environment"
    lane = {
        "host": run_command(
            (arguments.claude_bin, "--version"), cwd=root, evidence=environment, label="claude", timeout_seconds=30
        )["output"].strip(),
        "model": arguments.model,
        "effort": arguments.effort,
        "trials_per_arm": trials,
        "agent_tools": list(suite.agent_tools),
        "permission_mode": "bypassPermissions inside sandbox-exec",
        "rustc": run_command(("rustc", "--version"), cwd=root, evidence=environment, label="rustc", timeout_seconds=30)[
            "output"
        ].strip(),
    }
    report = build_report(suite, selected, trials, records, lane)
    report["evidence_root"] = str(root)
    return emit_report(report, arguments.output)


def command_regrade(arguments: argparse.Namespace) -> int:
    """Re-grade stored trials; for each case, the last evidence root that contains it wins."""
    suite = load_suite(Path(arguments.suite))
    roots = [Path(root).resolve(strict=True) for root in arguments.evidence_root]
    cases = {case.id: case for case in suite.cases}
    chosen: dict[str, Path] = {}
    for root in roots:
        for grade_path in root.glob("*/*/trial-*/grade.json"):
            if re.fullmatch(r"trial-[1-9]\d*", grade_path.parent.name):
                chosen[grade_path.parts[-4]] = root
    records: list[dict[str, Any]] = []
    for case_id, root in sorted(chosen.items()):
        for grade_path in sorted(root.glob(f"{case_id}/*/trial-*/grade.json")):
            if not re.fullmatch(r"trial-[1-9]\d*", grade_path.parent.name):
                continue
            arm = grade_path.parts[-3]
            if case_id not in cases or arm not in ARMS:
                raise EvalError(f"unexpected trial directory {grade_path.parent}")
            trial_root = grade_path.parent
            previous = read_json(grade_path)
            trace = parse_trace(
                (trial_root / "evidence" / "agent.stdout").read_text(encoding="utf-8", errors="replace")
            )
            workspace = trial_root / "repo"
            errors = [
                error
                for error in previous.get("agent_errors", [])
                if not error.startswith("edits outside the workspace:")
            ]
            errors.extend(edit_errors(workspace, trace))
            with tempfile.TemporaryDirectory(dir=trial_root) as directory:
                scratch = Path(directory)
                context = GradingContext(
                    workspace=shutil.copytree(workspace, scratch / "repo", symlinks=True),
                    case=cases[case_id],
                    suite=suite,
                    evidence=trial_root / "regrade-evidence",
                    target=scratch / "target",
                    final_text=trace["final_text"],
                    invoked_skills=trace["invoked_skills"],
                    arm=arm,
                )
                graded = grade(context)
            record = {**previous, **graded, "agent_errors": errors}
            if errors:
                record["critical_pass"] = False
            (trial_root / "regrade.json").write_text(format_json(record), encoding="utf-8")
            records.append(record)
    if not records:
        raise EvalError("no graded trials under the evidence roots")
    selected = [case for case in suite.cases if case.id in chosen]
    trials = max(int(record["trial"]) for record in records)
    lane = read_json(Path(arguments.source_report)).get("lane", {}) if arguments.source_report else {}
    report = build_report(suite, selected, trials, records, lane)
    report["evidence_roots"] = {case_id: str(root) for case_id, root in sorted(chosen.items())}
    report["regraded"] = True
    return emit_report(report, arguments.output)


def command_merge(arguments: argparse.Namespace) -> int:
    """Combine per-case results of several reports; later reports replace earlier ones per case."""
    suite = load_suite(Path(arguments.suite))
    known = {case.id for case in suite.cases}
    cases: dict[str, Any] = {}
    sources: dict[str, dict[str, Any]] = {}
    for path in arguments.report:
        report = read_json(Path(path))
        for case_id, summary in table(report.get("cases")).items():
            if case_id not in known:
                raise EvalError(f"{path}: unknown case {case_id}")
            arm_costs = [arm.get("cost_usd") for arm in table(summary.get("arms")).values()]
            cases[case_id] = summary
            sources[case_id] = {
                "report": str(Path(path).resolve()),
                "generated_at": report.get("generated_at"),
                "lane": table(report.get("lanes")).get(case_id) or report.get("lane"),
                "fixture_sha256": table(table(report.get("digests")).get("fixtures")).get(case_id),
                "graders_sha256": table(report.get("digests")).get("graders_sha256"),
                "cost_usd": None if None in arm_costs else round(sum(float(cost) for cost in arm_costs), 4),
            }
    selected = [case for case in suite.cases if case.id in cases]
    narrowed = Suite(
        suite.path, suite.toolchain, suite.trials_per_arm, suite.agent_tools, suite.thresholds, tuple(selected)
    )
    failures = check_thresholds(narrowed, cases)
    failures.extend(
        f"{case.id}: fixture changed since its trials ran"
        for case in selected
        if sources[case.id]["fixture_sha256"] != tree_sha256(case.fixture)
    )
    costs = [source["cost_usd"] for source in sources.values()]
    merged = {
        "schema_version": SCHEMA_VERSION,
        "suite": SUITE_NAME,
        "generated_at": datetime.now(tz=UTC).isoformat(timespec="seconds"),
        "status": "fail" if failures else "pass" if len(selected) == len(suite.cases) else "partial",
        "failures": failures,
        "digests": {
            "skill_sha256": tree_sha256(SKILL_ROOT),
            "suite_sha256": sha256_bytes(suite.path.read_bytes()),
            "graders_sha256": sha256_bytes(Path(__file__).read_bytes()),
            "fixtures": {case.id: tree_sha256(case.fixture) for case in selected},
        },
        "sources": sources,
        "total_cost_usd": round(sum(cost for cost in costs if cost is not None), 4),
        "cost_unrecorded_cases": sorted(case_id for case_id, source in sources.items() if source["cost_usd"] is None),
        "cases": cases,
    }
    return emit_report(merged, arguments.output)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--suite", default=str(DEFAULT_SUITE))
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("calibrate", help="validate graders against fixtures and a reference solution")
    run = commands.add_parser("run", help="run baseline and treatment agent trials")
    run.add_argument("--trials", type=int, default=None, help="override trials per arm")
    run.add_argument("--case", action="append", help="limit to a case id (repeatable)")
    run.add_argument("--output", help="write the report JSON here as well as stdout")
    run.add_argument(
        "--output-parent",
        required=True,
        help="parent directory for trial workspaces, outside the repository and TMPDIR",
    )
    run.add_argument("--claude-bin", default="claude")
    run.add_argument("--model", default="claude-sonnet-5")
    run.add_argument("--effort", default="xhigh")
    run.add_argument("--max-budget-usd", default="3.00", help="per agent trial")
    run.add_argument("--agent-timeout-seconds", type=int, default=900)
    run.add_argument("--jobs", type=int, default=1, help="concurrent agent trials")
    regrade = commands.add_parser("regrade", help="re-grade an existing evidence root with the current graders")
    regrade.add_argument(
        "--evidence-root", action="append", required=True, help="repeatable; later roots replace earlier ones per case"
    )
    regrade.add_argument("--source-report", help="original run report whose lane is carried over")
    regrade.add_argument("--output", help="write the report JSON here as well as stdout")
    merge = commands.add_parser("merge", help="combine per-case results of several reports")
    merge.add_argument("--report", action="append", required=True, help="repeatable; later reports win per case")
    merge.add_argument("--output", help="write the report JSON here as well as stdout")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    arguments = build_parser().parse_args(argv)
    try:
        if arguments.command == "calibrate":
            return command_calibrate(arguments)
        if arguments.command == "regrade":
            return command_regrade(arguments)
        if arguments.command == "merge":
            return command_merge(arguments)
        return command_run(arguments)
    except EvalError as error:
        sys.stderr.write(f"error: {error}\n")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
