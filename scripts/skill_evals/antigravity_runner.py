from __future__ import annotations

import json
import os
import secrets
import selectors
import shutil
import signal
import stat
import subprocess  # nosec B404
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field
from fcntl import LOCK_EX, LOCK_NB, LOCK_UN, flock
from hashlib import sha256
from pathlib import Path
from typing import Any

from .validation import is_within

DEFAULT_MODEL = "gemini-3.7-flash-high"
PREFLIGHT_RECEIPT = "AGY_STRUCTURED_PREFLIGHT_OK"
PREFLIGHT_SCHEMA = json.dumps(
    {
        "type": "object",
        "properties": {"preflight": {"const": PREFLIGHT_RECEIPT}},
        "required": ["preflight"],
        "additionalProperties": False,
    },
    separators=(",", ":"),
)
DEFAULT_EXECUTION_LOCK = Path(f"/private/tmp/agent-skills-antigravity-evaluation-{os.getuid()}.lock")
DEFAULT_EXECUTION_GUARD = Path(f"/private/tmp/agent-skills-antigravity-evaluation-{os.getuid()}.guard")
HOST_GUARD_FILE_ENV = "AGENT_SKILLS_AGY_GUARD_FILE"
HOST_GUARD_TOKEN_ENV = "AGENT_SKILLS_AGY_GUARD_TOKEN"


@dataclass(frozen=True)
class AntigravityResult:
    exit_code: int
    conversation_id: str | None
    response: str | None
    structured_output: dict[str, Any] | None
    trace_errors: tuple[str, ...]
    credential_removed_after_init: bool
    ambient_brain_unchanged: bool
    ambient_conversation_state_absent: bool
    process_cleanup: str
    expanded_skill_names: tuple[str, ...]

    @property
    def valid(self) -> bool:
        return not self.trace_errors and self.ambient_conversation_state_absent


@dataclass
class AntigravityExecutionLease:
    lock_path: Path
    guard_path: Path
    owner_pid: int
    _descriptor: int = field(repr=False)
    _guard_token: str = field(repr=False)
    active: bool = True


@dataclass(frozen=True)
class KeychainSnapshot:
    database_sha256: str
    target_credential_sha256: str
    target_item_metadata_sha256: str
    default_keychain_sha256: str
    search_list_sha256: str


def _active_antigravity_processes(
    *,
    allowed_process_group: int | None = None,
    allowed_ancestor_pid: int | None = None,
) -> tuple[int, ...]:
    process_list = subprocess.run(  # nosec B603
        ["/bin/ps", "-axo", "pid=,ppid=,pgid=,comm="],
        check=False,
        capture_output=True,
        text=True,
    )
    if process_list.returncode != 0:
        raise RuntimeError("could not inspect active Antigravity processes")
    processes: dict[int, tuple[int, int, str]] = {}
    for line in process_list.stdout.splitlines():
        fields = line.strip().split(None, 3)
        if len(fields) != 4:
            continue
        raw_pid, raw_parent, raw_group, command = fields
        try:
            pid = int(raw_pid)
            parent = int(raw_parent)
            process_group = int(raw_group)
        except ValueError:
            continue
        processes[pid] = (parent, process_group, command)

    def is_owned_descendant(pid: int) -> bool:
        if allowed_ancestor_pid is None:
            return False
        current = pid
        visited: set[int] = set()
        while current not in visited:
            if current == allowed_ancestor_pid:
                return True
            visited.add(current)
            process = processes.get(current)
            if process is None:
                return False
            current = process[0]
        return False

    active: list[int] = []
    for pid, (_parent, process_group, command) in processes.items():
        if Path(command).name not in {"agy", "agy-real"}:
            continue
        if allowed_process_group is not None and process_group == allowed_process_group:
            continue
        if is_owned_descendant(pid):
            continue
        active.append(pid)
    return tuple(active)


def _write_execution_guard(guard_path: Path, guard_token: str) -> None:
    guard_path.parent.mkdir(parents=True, exist_ok=True)
    temporary_guard = guard_path.with_name(f".{guard_path.name}.{os.getpid()}.{secrets.token_hex(8)}")
    descriptor = os.open(temporary_guard, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    try:
        os.write(descriptor, f"{guard_token}\n".encode())
        os.fsync(descriptor)
    finally:
        os.close(descriptor)
    os.replace(temporary_guard, guard_path)
    guard_path.chmod(0o600)


def _remove_execution_guard(guard_path: Path, guard_token: str) -> None:
    with suppress(OSError):
        guard_is_owned = (
            guard_path.is_file()
            and not guard_path.is_symlink()
            and guard_path.read_text(encoding="utf-8").strip() == guard_token
        )
        if guard_is_owned:
            guard_path.unlink()


@contextmanager
def antigravity_execution_lease(
    *,
    lock_path: Path = DEFAULT_EXECUTION_LOCK,
    guard_path: Path = DEFAULT_EXECUTION_GUARD,
    quiet_seconds: float = 30.0,
    wait_timeout_seconds: float = 60.0,
    poll_seconds: float = 0.25,
) -> Iterator[AntigravityExecutionLease]:
    if quiet_seconds < 0 or wait_timeout_seconds < 0 or poll_seconds <= 0:
        raise ValueError("Antigravity lease timings must be non-negative with a positive poll interval")
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    descriptor = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
    os.fchmod(descriptor, 0o600)
    guard_token = secrets.token_urlsafe(32)
    guard_installed = False
    try:
        try:
            flock(descriptor, LOCK_EX | LOCK_NB)
        except BlockingIOError as error:
            raise RuntimeError("another Antigravity evaluation holds the execution lease") from error
        _write_execution_guard(guard_path, guard_token)
        guard_installed = True
        deadline = time.monotonic() + wait_timeout_seconds
        quiet_since: float | None = None
        while True:
            now = time.monotonic()
            active = _active_antigravity_processes()
            if active:
                quiet_since = None
            elif quiet_since is None:
                quiet_since = now
            if quiet_since is not None and now - quiet_since >= quiet_seconds:
                break
            if now >= deadline:
                raise RuntimeError(f"foreign Antigravity processes prevent an exclusive run: {list(active)}")
            time.sleep(min(poll_seconds, max(0.0, deadline - now)))
        lease = AntigravityExecutionLease(
            lock_path=lock_path,
            guard_path=guard_path,
            owner_pid=os.getpid(),
            _descriptor=descriptor,
            _guard_token=guard_token,
        )
        try:
            yield lease
        finally:
            lease.active = False
    finally:
        if guard_installed:
            _remove_execution_guard(guard_path, guard_token)
        with suppress(OSError):
            flock(descriptor, LOCK_UN)
        os.close(descriptor)


def _refuse_existing(path: Path, label: str) -> None:
    if path.exists() or path.is_symlink():
        raise ValueError(f"refusing to overwrite {label}: {path}")


def _prepare_private_output(path: Path, label: str) -> None:
    _refuse_existing(path, label)
    parent = path.parent.absolute()
    missing: list[Path] = []
    current = parent
    while not current.exists():
        if current.is_symlink():
            raise ValueError(f"{label} parent must not contain symlinks")
        missing.append(current)
        current = current.parent
    if current.is_symlink() or not current.is_dir():
        raise ValueError(f"{label} parent must be a directory without symlinks")
    for directory in reversed(missing):
        directory.mkdir(mode=0o700)
        directory.chmod(0o700)
    if parent.is_symlink() or not parent.is_dir():
        raise ValueError(f"{label} parent must be a directory without symlinks")
    if stat.S_IMODE(parent.stat().st_mode) & 0o077:
        raise ValueError(f"{label} parent must not grant group or other access")


def _write_private_text(path: Path, content: str) -> None:
    with path.open("x", encoding="utf-8") as output:
        os.fchmod(output.fileno(), 0o600)
        output.write(content)


def _validate_external_root(path: Path, forbidden_roots: tuple[Path, ...]) -> Path:
    absolute = path.absolute()
    if absolute.is_symlink():
        raise ValueError("Antigravity state root must not be a symlink")
    absolute = absolute.resolve(strict=False)
    if absolute == Path.home() or absolute == Path("/"):
        raise ValueError("Antigravity state root must be a narrow disposable directory")
    for forbidden in forbidden_roots:
        resolved_forbidden = forbidden.resolve()
        if is_within(absolute, resolved_forbidden):
            raise ValueError(f"Antigravity state root must remain outside {resolved_forbidden}")
    current = absolute
    while current != current.parent:
        if current.is_symlink():
            raise ValueError("Antigravity state root must not contain symlinks")
        current = current.parent
    _refuse_existing(absolute, "Antigravity state root")
    absolute.mkdir(parents=True, mode=0o700)
    absolute.chmod(0o700)
    return absolute


def _tree_metadata(root: Path) -> str:
    if not root.exists():
        return sha256(b"absent\n").hexdigest()
    records: list[bytes] = []
    for path in sorted(root.rglob("*")):
        relative = path.relative_to(root).as_posix()
        details = path.lstat()
        kind = "symlink" if path.is_symlink() else "dir" if path.is_dir() else "file"
        records.append(
            f"{relative}\0{kind}\0{stat.S_IMODE(details.st_mode):o}\0{details.st_size}\0{details.st_mtime_ns}\n".encode()
        )
    return sha256(b"".join(records)).hexdigest()


def _bundle_digest(root: Path) -> str:
    records: list[bytes] = []
    for path in sorted(root.rglob("*")):
        relative = path.relative_to(root)
        if path.is_symlink():
            raise ValueError(f"Antigravity skill bundle contains a symlink: {relative}")
        if path.is_file():
            records.append(
                relative.as_posix().encode("utf-8")
                + b"\0"
                + sha256(path.read_bytes()).hexdigest().encode("ascii")
                + b"\n"
            )
    return sha256(b"".join(records)).hexdigest()


def _read_settings_file(settings_file: Path) -> tuple[bytes, str]:
    source = settings_file.absolute()
    if source.is_symlink():
        raise ValueError("Antigravity settings file must not be a symlink")
    source = source.resolve(strict=False)
    if not source.is_file():
        raise ValueError("Antigravity settings file must be a regular file")
    settings_bytes = source.read_bytes()
    try:
        settings = json.loads(settings_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ValueError("Antigravity settings file must contain valid UTF-8 JSON") from error
    if not isinstance(settings, dict):
        raise ValueError("Antigravity settings file must contain a JSON object")
    return settings_bytes, sha256(settings_bytes).hexdigest()


def _stage_settings(state_cli_root: Path, settings_bytes: bytes, settings_sha256: str) -> dict[str, str]:
    settings_path = state_cli_root / "settings.json"
    _refuse_existing(settings_path, "Antigravity settings")
    with settings_path.open("xb") as settings_output:
        settings_output.write(settings_bytes)
    settings_path.chmod(0o600)
    return {
        "relative_path": ".gemini/antigravity-cli/settings.json",
        "sha256": settings_sha256,
        "mode": "0600",
    }


def _build_command(
    runner: str,
    *,
    project_root: Path,
    prompt: str,
    model: str,
    effort: str,
    log_path: Path,
    timeout_seconds: int,
    json_schema: str | None,
) -> list[str]:
    command = [
        runner,
        "--add-dir",
        str(project_root),
        "--mode",
        "plan",
        "--sandbox",
        "--output-format",
        "stream-json",
        "--model",
        model,
        "--effort",
        effort,
        "--print-timeout",
        f"{timeout_seconds}s",
        "--log-file",
        str(log_path),
    ]
    if json_schema is not None:
        command.extend(["--json-schema", json_schema])
    # --prompt is prompt-valued. Keep it last so the prompt can never consume a later option.
    command.extend(["--prompt", prompt])
    return command


def _validate_trace(
    records: list[dict[str, Any]],
    *,
    model: str,
    exit_code: int,
    require_tool_free: bool,
    terminated_after_terminal_result: bool,
    expected_expanded_skill: str | None,
) -> tuple[list[str], str | None, str | None, dict[str, Any] | None, tuple[str, ...]]:
    errors: list[str] = []
    init_records = [record for record in records if record.get("event") == "init"]
    result_records = [record for record in records if record.get("event") == "result"]
    if len(init_records) != 1:
        errors.append("structured trace must contain exactly one init event")
    if len(result_records) != 1:
        errors.append("structured trace must contain exactly one result event")
    if records and records[-1].get("event") != "result":
        errors.append("structured trace must end with a result event")
    if exit_code != 0 and not terminated_after_terminal_result:
        errors.append(f"Antigravity exited with status {exit_code}")

    conversation_id: str | None = None
    response: str | None = None
    structured_output: dict[str, Any] | None = None
    expanded_skill_names: tuple[str, ...] = ()
    if len(init_records) == 1:
        init = init_records[0]
        conversation_id = init.get("conversation_id") if isinstance(init.get("conversation_id"), str) else None
        init_payload = init.get("init")
        if not conversation_id:
            errors.append("init event must contain a conversation_id")
        if not isinstance(init_payload, dict) or init_payload.get("model") != model:
            errors.append("init event model does not match the requested model")
        elif isinstance(init_payload.get("expanded_commands"), list):
            expanded_skill_names = tuple(
                command["name"]
                for command in init_payload["expanded_commands"]
                if isinstance(command, dict) and command.get("type") == "skill" and isinstance(command.get("name"), str)
            )
    if expected_expanded_skill is not None and expected_expanded_skill not in expanded_skill_names:
        errors.append(f"init event did not expand the required skill: {expected_expanded_skill}")
    if len(result_records) == 1:
        result_payload = result_records[0].get("result")
        if not isinstance(result_payload, dict):
            errors.append("result event payload must be an object")
        else:
            if result_payload.get("status") != "SUCCESS":
                errors.append("result event status must be SUCCESS")
            raw_response = result_payload.get("response")
            if not isinstance(raw_response, str) or not raw_response:
                errors.append("result event response must be a non-empty string")
            else:
                response = raw_response
            raw_structured_output = result_payload.get("structured_output")
            if isinstance(raw_structured_output, dict):
                structured_output = raw_structured_output
            result_conversation = result_payload.get("conversation_id")
            if conversation_id and result_conversation != conversation_id:
                errors.append("result conversation_id does not match init")

    if require_tool_free:
        tool_events = [
            record
            for record in records
            if record.get("event") == "step_update"
            and isinstance(record.get("step_update"), dict)
            and record["step_update"].get("step_type") == "tool"
        ]
        if tool_events:
            errors.append("structured-output preflight must not contain tool events")
    return errors, conversation_id, response, structured_output, expanded_skill_names


def _stop_process_group(process: subprocess.Popen[bytes]) -> tuple[int, str]:
    try:
        os.killpg(process.pid, signal.SIGTERM)
    except ProcessLookupError:
        return process.wait(), "already-exited"
    try:
        return process.wait(timeout=2), "terminated"
    except subprocess.TimeoutExpired:
        with suppress(ProcessLookupError):
            os.killpg(process.pid, signal.SIGKILL)
        return process.wait(), "killed"


def _validate_keychain_credential(
    keychain: Path,
    *,
    account: str,
    service: str,
) -> Path:
    if sys.platform != "darwin":
        raise ValueError("Antigravity source keychain authentication requires macOS")
    source = keychain.absolute()
    if source.is_symlink():
        raise ValueError("Antigravity source keychain must not be a symlink")
    source = source.resolve(strict=False)
    if not source.is_file():
        raise ValueError("Antigravity source keychain is missing")
    credential = subprocess.run(  # nosec B603
        [
            "/usr/bin/security",
            "find-generic-password",
            "-a",
            account,
            "-s",
            service,
            str(source),
        ],
        check=False,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    if credential.returncode != 0:
        raise ValueError("Antigravity source keychain credential is missing")
    return source


def _security_output_sha256(arguments: list[str]) -> str:
    result = subprocess.run(  # nosec B603
        ["/usr/bin/security", *arguments],
        check=False,
        stdin=subprocess.DEVNULL,
        capture_output=True,
    )
    if result.returncode != 0:
        raise RuntimeError("failed to fingerprint Antigravity Keychain state")
    return sha256(result.stdout).hexdigest()


def _capture_keychain_snapshot(
    keychain: Path,
    *,
    account: str,
    service: str,
) -> KeychainSnapshot:
    target_credential_sha256 = _security_output_sha256(
        ["find-generic-password", "-a", account, "-s", service, "-w", str(keychain)]
    )
    target_item_metadata_sha256 = _security_output_sha256(
        ["find-generic-password", "-a", account, "-s", service, str(keychain)]
    )
    default_keychain_sha256 = _security_output_sha256(["default-keychain", "-d", "user"])
    search_list_sha256 = _security_output_sha256(["list-keychains", "-d", "user"])
    return KeychainSnapshot(
        database_sha256=sha256(keychain.read_bytes()).hexdigest(),
        target_credential_sha256=target_credential_sha256,
        target_item_metadata_sha256=target_item_metadata_sha256,
        default_keychain_sha256=default_keychain_sha256,
        search_list_sha256=search_list_sha256,
    )


def _keychain_snapshot_errors(before: KeychainSnapshot, after: KeychainSnapshot) -> list[str]:
    errors: list[str] = []
    if before.target_credential_sha256 != after.target_credential_sha256:
        errors.append("the target Antigravity credential changed during the run")
    if before.target_item_metadata_sha256 != after.target_item_metadata_sha256:
        errors.append("the target Antigravity Keychain item metadata changed during the run")
    if before.default_keychain_sha256 != after.default_keychain_sha256:
        errors.append("the user default Keychain changed during the run")
    if before.search_list_sha256 != after.search_list_sha256:
        errors.append("the user Keychain search list changed during the run")
    return errors


def _keychain_snapshot_metadata(
    before: KeychainSnapshot | None,
    after: KeychainSnapshot | None,
) -> dict[str, Any]:
    if before is None:
        return {}
    target_unchanged = (
        after is not None
        and before.target_credential_sha256 == after.target_credential_sha256
        and before.target_item_metadata_sha256 == after.target_item_metadata_sha256
        and before.default_keychain_sha256 == after.default_keychain_sha256
        and before.search_list_sha256 == after.search_list_sha256
    )
    database_unchanged = after is not None and before.database_sha256 == after.database_sha256
    return {
        "source_before_sha256": before.database_sha256,
        "source_after_sha256": after.database_sha256 if after is not None else None,
        "source_unchanged": target_unchanged,
        "source_database_unchanged": database_unchanged,
        "non_target_database_drift": after is not None and target_unchanged and not database_unchanged,
        "target_credential_before_sha256": before.target_credential_sha256,
        "target_credential_after_sha256": after.target_credential_sha256 if after is not None else None,
        "target_credential_unchanged": (
            after is not None and before.target_credential_sha256 == after.target_credential_sha256
        ),
        "target_item_metadata_before_sha256": before.target_item_metadata_sha256,
        "target_item_metadata_after_sha256": after.target_item_metadata_sha256 if after is not None else None,
        "target_item_metadata_unchanged": (
            after is not None and before.target_item_metadata_sha256 == after.target_item_metadata_sha256
        ),
        "default_keychain_before_sha256": before.default_keychain_sha256,
        "default_keychain_after_sha256": after.default_keychain_sha256 if after is not None else None,
        "default_keychain_unchanged": (
            after is not None and before.default_keychain_sha256 == after.default_keychain_sha256
        ),
        "search_list_before_sha256": before.search_list_sha256,
        "search_list_after_sha256": after.search_list_sha256 if after is not None else None,
        "search_list_unchanged": after is not None and before.search_list_sha256 == after.search_list_sha256,
    }


def _prepare_disposable_keychain(
    state_root: Path,
    environment: dict[str, str],
    timeout_seconds: int,
    source_keychain: Path | None = None,
) -> tuple[Path | None, str | None]:
    if sys.platform != "darwin":
        return None, None

    keychain_root = state_root / "Library" / "Keychains" if source_keychain is not None else state_root / ".keychain"
    shim_root = state_root / ".local" / "bin"
    keychain_root.mkdir(parents=True, mode=0o700)
    shim_root.mkdir(parents=True, mode=0o700)
    keychain_path = keychain_root / ("login.keychain-db" if source_keychain is not None else "antigravity.keychain-db")
    keychain_password = secrets.token_urlsafe(32)
    sandbox_profile: str | None = None

    try:
        commands: list[list[str]] = []
        if source_keychain is not None:
            keychain_path.symlink_to(source_keychain)
            denied_paths = (source_keychain, Path(f"{source_keychain}-wal"), Path(f"{source_keychain}-shm"))
            rules = ["(version 1)", "(allow default)"]
            for denied_path in denied_paths:
                escaped_path = str(denied_path).replace("\\", "\\\\").replace('"', '\\"')
                rules.append(f'(deny file-write* (literal "{escaped_path}"))')
            sandbox_profile = "\n".join(rules) + "\n"
        else:
            commands.extend(
                (
                    ["/usr/bin/security", "create-keychain", "-p", keychain_password, str(keychain_path)],
                    ["/usr/bin/security", "unlock-keychain", "-p", keychain_password, str(keychain_path)],
                    [
                        "/usr/bin/security",
                        "set-keychain-settings",
                        "-t",
                        str(timeout_seconds + 30),
                        str(keychain_path),
                    ],
                )
            )
        commands.extend(
            (
                ["/usr/bin/security", "default-keychain", "-d", "user", "-s", str(keychain_path)],
                ["/usr/bin/security", "list-keychains", "-d", "user", "-s", str(keychain_path)],
            )
        )
        for command in commands:
            subprocess.run(  # nosec B603
                command,
                check=True,
                env=environment,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
    except (OSError, subprocess.CalledProcessError) as error:
        with suppress(OSError):
            keychain_path.unlink()
        raise RuntimeError("failed to prepare the disposable Antigravity keychain") from error

    security_shim = shim_root / "security"
    try:
        security_shim.write_text(
            "#!/bin/sh\n"
            'case "$1" in\n'
            "  add-generic-password|find-generic-password|delete-generic-password)\n"
            '    exec /usr/bin/security "$@" "$AGY_EVAL_KEYCHAIN"\n'
            "    ;;\n"
            "  *)\n"
            '    exec /usr/bin/security "$@"\n'
            "    ;;\n"
            "esac\n",
            encoding="utf-8",
        )
        security_shim.chmod(0o700)
    except OSError as error:
        _delete_disposable_keychain(keychain_path, environment)
        raise RuntimeError("failed to prepare the disposable Antigravity keychain") from error
    environment["AGY_EVAL_KEYCHAIN"] = str(keychain_path)
    environment["PATH"] = f"{shim_root}{os.pathsep}{environment.get('PATH', '/usr/bin:/bin')}"
    return keychain_path, sandbox_profile


def _delete_disposable_keychain(keychain_path: Path | None, environment: dict[str, str]) -> bool:
    if keychain_path is None:
        return True
    if not keychain_path.is_symlink():
        with suppress(OSError, subprocess.CalledProcessError):
            subprocess.run(  # nosec B603
                ["/usr/bin/security", "delete-keychain", str(keychain_path)],
                check=True,
                env=environment,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
    with suppress(OSError):
        keychain_path.unlink()
    return not keychain_path.exists()


def _delete_disposable_credential(credential_path: Path) -> bool:
    with suppress(FileNotFoundError):
        credential_path.unlink()
    return not credential_path.exists() and not credential_path.is_symlink()


def _run_antigravity_locked(
    *,
    project_root: Path,
    state_root: Path,
    credential_file: Path | None,
    prompt: str,
    stdout_path: Path,
    stderr_path: Path,
    final_response_path: Path,
    metadata_path: Path,
    repository_root: Path,
    runner: str = "agy",
    model: str = DEFAULT_MODEL,
    effort: str = "high",
    timeout_seconds: int = 300,
    json_schema: str | None = None,
    require_tool_free: bool = False,
    skill_bundle: Path | None = None,
    expected_expanded_skill: str | None = None,
    settings_file: Path | None = None,
    credential_keychain: Path | None = None,
    credential_keychain_account: str = "antigravity",
    credential_keychain_service: str = "gemini",
    execution_lease: AntigravityExecutionLease,
) -> AntigravityResult:
    project_root = project_root.resolve()
    repository_root = repository_root.resolve()
    if not project_root.is_dir():
        raise ValueError("Antigravity project root must be an existing directory")
    if (credential_file is None) == (credential_keychain is None):
        raise ValueError("provide exactly one Antigravity credential file or source keychain")
    resolved_credential_file: Path | None = None
    resolved_credential_keychain: Path | None = None
    credential_keychain_before: KeychainSnapshot | None = None
    if credential_file is not None:
        resolved_credential_file = credential_file.resolve()
        if not resolved_credential_file.is_file():
            raise ValueError("Antigravity credential file is missing")
    elif credential_keychain is not None:
        resolved_credential_keychain = _validate_keychain_credential(
            credential_keychain,
            account=credential_keychain_account,
            service=credential_keychain_service,
        )
        credential_keychain_before = _capture_keychain_snapshot(
            resolved_credential_keychain,
            account=credential_keychain_account,
            service=credential_keychain_service,
        )
    settings_payload = _read_settings_file(settings_file) if settings_file is not None else None
    for path, label in (
        (stdout_path, "Antigravity stdout"),
        (stderr_path, "Antigravity stderr"),
        (final_response_path, "Antigravity final response"),
        (metadata_path, "Antigravity run metadata"),
    ):
        _prepare_private_output(path, label)

    state_root = _validate_external_root(state_root, (repository_root, project_root))
    state_cli_root = state_root / ".gemini" / "antigravity-cli"
    state_cli_root.mkdir(parents=True, mode=0o700)
    staged_settings = None
    if settings_payload is not None:
        staged_settings = _stage_settings(state_cli_root, *settings_payload)
    staged_skill: dict[str, str] | None = None
    if skill_bundle is not None:
        source_skill = skill_bundle.resolve()
        skill_md = source_skill / "SKILL.md"
        if not source_skill.is_dir() or not skill_md.is_file():
            raise ValueError("Antigravity skill bundle must contain SKILL.md")
        bundle_digest = _bundle_digest(source_skill)
        installed_skill = state_cli_root / "skills" / source_skill.name
        installed_skill.parent.mkdir(parents=True, mode=0o700)
        shutil.copytree(source_skill, installed_skill)
        staged_skill = {
            "name": source_skill.name,
            "install_root": str(installed_skill),
            "bundle_sha256": bundle_digest,
            "skill_md_sha256": sha256(skill_md.read_bytes()).hexdigest(),
        }
    disposable_credential = state_cli_root / "antigravity-oauth-token"

    ambient_brain = (
        resolved_credential_file.parent / "brain"
        if resolved_credential_file is not None
        else Path.home() / ".gemini" / "antigravity-cli" / "brain"
    )
    ambient_before = _tree_metadata(ambient_brain)
    command = _build_command(
        runner,
        project_root=project_root,
        prompt=prompt,
        model=model,
        effort=effort,
        log_path=Path(os.devnull),
        timeout_seconds=timeout_seconds,
        json_schema=json_schema,
    )
    environment = os.environ.copy()
    environment.update(
        {
            HOST_GUARD_FILE_ENV: str(execution_lease.guard_path),
            HOST_GUARD_TOKEN_ENV: execution_lease._guard_token,
            "HOME": str(state_root),
            "XDG_CACHE_HOME": str(state_root / ".cache"),
            "XDG_CONFIG_HOME": str(state_root / ".config"),
            "XDG_DATA_HOME": str(state_root / ".local" / "share"),
        }
    )
    disposable_keychain: Path | None = None
    sandbox_profile_sha256: str | None = None
    records: list[dict[str, Any]] = []
    parse_errors: list[str] = []
    credential_removed_after_init = False
    process: subprocess.Popen[bytes] | None = None
    selector: selectors.BaseSelector | None = None
    process_cleanup = "clean-exit"
    terminated_after_terminal_result = False
    credential_file_disposed_after_run = False
    keychain_disposed_after_run = False
    try:
        if resolved_credential_file is not None:
            shutil.copyfile(resolved_credential_file, disposable_credential)
            disposable_credential.chmod(0o600)
        disposable_keychain, keychain_sandbox_profile = _prepare_disposable_keychain(
            state_root,
            environment,
            timeout_seconds,
            resolved_credential_keychain,
        )
        if keychain_sandbox_profile is not None:
            # Launch and attest the same immutable policy, never a file in the runner's writable HOME.
            sandbox_profile_sha256 = sha256(keychain_sandbox_profile.encode("utf-8")).hexdigest()
            command = ["/usr/bin/sandbox-exec", "-p", keychain_sandbox_profile, *command]
        with (
            stdout_path.open("xb") as stdout_file,
            stderr_path.open("x", encoding="utf-8") as stderr_file,
        ):
            os.fchmod(stdout_file.fileno(), 0o600)
            os.fchmod(stderr_file.fileno(), 0o600)
            # The caller selects a local harness executable; no shell is involved.
            process = subprocess.Popen(  # nosec B603
                command,
                cwd=project_root,
                env=environment,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=stderr_file,
                start_new_session=True,
            )
            if process.stdout is None:
                raise RuntimeError("Antigravity stdout pipe is unavailable")
            selector = selectors.DefaultSelector()
            selector.register(process.stdout, selectors.EVENT_READ)
            pending = b""
            line_number = 0
            stdout_eof = False
            terminal_seen_at: float | None = None
            drain_deadline: float | None = None
            started_at = time.monotonic()
            last_process_check = 0.0

            def consume_line(raw_line: bytes) -> None:
                nonlocal credential_removed_after_init, line_number, terminal_seen_at
                line_number += 1
                try:
                    line = raw_line.decode("utf-8")
                except UnicodeDecodeError:
                    parse_errors.append(f"stdout line {line_number} is not UTF-8")
                    return
                try:
                    record = json.loads(line)
                except json.JSONDecodeError:
                    parse_errors.append(f"stdout line {line_number} is not JSON")
                    return
                if not isinstance(record, dict):
                    parse_errors.append(f"stdout line {line_number} is not a JSON object")
                    return
                records.append(record)
                if record.get("event") == "init" and disposable_credential.exists():
                    disposable_credential.unlink()
                    credential_removed_after_init = True
                if record.get("event") == "result":
                    terminal_seen_at = time.monotonic()

            while True:
                now = time.monotonic()
                if process.poll() is None and now - last_process_check >= 0.5:
                    last_process_check = now
                    try:
                        foreign_processes = _active_antigravity_processes(
                            allowed_process_group=process.pid,
                            allowed_ancestor_pid=process.pid,
                        )
                    except RuntimeError as error:
                        foreign_processes = ()
                        parse_errors.append(str(error))
                        exit_code, stop_method = _stop_process_group(process)
                        process_cleanup = f"{stop_method}-after-process-inspection-failure"
                    if foreign_processes:
                        parse_errors.append(
                            f"foreign Antigravity processes appeared during the run: {list(foreign_processes)}"
                        )
                        exit_code, stop_method = _stop_process_group(process)
                        process_cleanup = f"{stop_method}-after-exclusivity-breach"
                if terminal_seen_at is not None and process.poll() is None and now - terminal_seen_at >= 2:
                    exit_code, stop_method = _stop_process_group(process)
                    process_cleanup = f"{stop_method}-after-terminal-result"
                    terminated_after_terminal_result = True
                elif terminal_seen_at is None and process.poll() is None and now - started_at >= timeout_seconds:
                    exit_code, stop_method = _stop_process_group(process)
                    process_cleanup = f"{stop_method}-after-hard-timeout"
                    parse_errors.append("Antigravity process exceeded the hard wall-clock timeout")

                if process.poll() is not None:
                    # A detached descendant can keep the pipe open after the runner exits.
                    if drain_deadline is None:
                        drain_deadline = time.monotonic() + 2
                    if stdout_eof or now >= drain_deadline:
                        exit_code = process.returncode
                        if not stdout_eof and process_cleanup == "clean-exit":
                            process_cleanup = "bounded-drain-after-process-exit"
                        break
                    next_deadline = drain_deadline
                elif terminal_seen_at is not None:
                    next_deadline = terminal_seen_at + 2
                else:
                    next_deadline = started_at + timeout_seconds
                wait_seconds = max(0.0, min(0.25, next_deadline - time.monotonic()))
                for key, _mask in selector.select(wait_seconds):
                    chunk = os.read(key.fd, 65536)
                    if not chunk:
                        selector.unregister(key.fileobj)
                        stdout_eof = True
                        continue
                    stdout_file.write(chunk)
                    stdout_file.flush()
                    pending += chunk
                    while b"\n" in pending:
                        raw_line, pending = pending.split(b"\n", 1)
                        consume_line(raw_line)

            if pending:
                consume_line(pending)
            selector.close()
            process.stdout.close()
    finally:
        try:
            if process is not None and process.poll() is None:
                _stop_process_group(process)
        finally:
            try:
                if selector is not None:
                    selector.close()
                if process is not None and process.stdout is not None:
                    process.stdout.close()
            finally:
                try:
                    credential_file_disposed_after_run = _delete_disposable_credential(disposable_credential)
                finally:
                    keychain_disposed_after_run = _delete_disposable_keychain(disposable_keychain, environment)

    trace_errors, conversation_id, response, structured_output, expanded_skill_names = _validate_trace(
        records,
        model=model,
        exit_code=exit_code,
        require_tool_free=require_tool_free,
        terminated_after_terminal_result=terminated_after_terminal_result,
        expected_expanded_skill=expected_expanded_skill,
    )
    trace_errors = [*parse_errors, *trace_errors]
    credential_keychain_after: KeychainSnapshot | None = None
    if resolved_credential_keychain is not None:
        try:
            credential_keychain_after = _capture_keychain_snapshot(
                resolved_credential_keychain,
                account=credential_keychain_account,
                service=credential_keychain_service,
            )
        except RuntimeError:
            trace_errors.append("failed to fingerprint Antigravity Keychain state after the run")
        if credential_keychain_before is not None and credential_keychain_after is not None:
            trace_errors.extend(_keychain_snapshot_errors(credential_keychain_before, credential_keychain_after))
    if not credential_file_disposed_after_run:
        trace_errors.append("the disposable Antigravity credential file was not removed after the run")
    if not keychain_disposed_after_run:
        trace_errors.append("the disposable Antigravity keychain was not removed after the run")
    _write_private_text(final_response_path, response if response is not None else "")
    ambient_after = _tree_metadata(ambient_brain)
    ambient_brain_unchanged = ambient_before == ambient_after
    ambient_conversation_state_absent = conversation_id is not None and not (ambient_brain / conversation_id).exists()
    if not ambient_conversation_state_absent:
        trace_errors.append("the current conversation wrote ambient Antigravity brain state")
    command[-1] = "<PROMPT>"
    if keychain_sandbox_profile is not None:
        command[2] = "<SANDBOX_PROFILE>"
    metadata = {
        "schema_version": 1,
        "runner": runner,
        "model": model,
        "effort": effort,
        "command": command,
        "prompt_sha256": sha256(prompt.encode("utf-8")).hexdigest(),
        "state_root": str(state_root),
        "state_brain_root": str(state_cli_root / "brain"),
        "staged_settings": staged_settings,
        "staged_skill": staged_skill,
        "credential_source": (
            {
                "kind": "macos-keychain",
                "account": credential_keychain_account,
                "service": credential_keychain_service,
                "source_keychain": str(resolved_credential_keychain),
                "write_policy": "source-keychain-read-only-via-sandbox",
                "sandbox_profile_sha256": sandbox_profile_sha256,
                **_keychain_snapshot_metadata(credential_keychain_before, credential_keychain_after),
            }
            if resolved_credential_keychain is not None
            else {"kind": "legacy-file", "staged_with_mode": "0600"}
        ),
        "credential_removed_after_init": credential_removed_after_init,
        "credential_file_disposed_after_run": credential_file_disposed_after_run,
        "keychain_disposed_after_run": keychain_disposed_after_run,
        "credential_disposed_after_run": credential_file_disposed_after_run and keychain_disposed_after_run,
        "ambient_brain_before_sha256": ambient_before,
        "ambient_brain_after_sha256": ambient_after,
        "ambient_brain_unchanged": ambient_brain_unchanged,
        "ambient_conversation_state_absent": ambient_conversation_state_absent,
        "exit_code": exit_code,
        "process_cleanup": process_cleanup,
        "conversation_id": conversation_id,
        "structured_output": structured_output,
        "expanded_skill_names": list(expanded_skill_names),
        "trace_errors": trace_errors,
        "stdout_sha256": sha256(stdout_path.read_bytes()).hexdigest(),
        "stderr_sha256": sha256(stderr_path.read_bytes()).hexdigest(),
        "final_response_sha256": sha256(final_response_path.read_bytes()).hexdigest(),
    }
    _write_private_text(metadata_path, f"{json.dumps(metadata, indent=2)}\n")
    return AntigravityResult(
        exit_code=exit_code,
        conversation_id=conversation_id,
        response=response,
        structured_output=structured_output,
        trace_errors=tuple(trace_errors),
        credential_removed_after_init=credential_removed_after_init,
        ambient_brain_unchanged=ambient_brain_unchanged,
        ambient_conversation_state_absent=ambient_conversation_state_absent,
        process_cleanup=process_cleanup,
        expanded_skill_names=expanded_skill_names,
    )


def _validate_explicit_invocation(
    prompt: str,
    *,
    expected_expanded_skill: str | None,
    expected_invocation: str | None,
) -> None:
    invocation = expected_invocation
    if expected_expanded_skill is not None and invocation is None:
        invocation = f"/{expected_expanded_skill}"
    if invocation is None:
        return
    if not invocation or "\n" in invocation or "\r" in invocation:
        raise ValueError("Antigravity expected invocation must be one non-empty line")
    if not prompt.startswith(invocation) or prompt.splitlines()[0] != invocation:
        raise ValueError("Antigravity explicit invocation must be the first prompt line")


def run_antigravity(
    *,
    project_root: Path,
    state_root: Path,
    credential_file: Path | None,
    prompt: str,
    stdout_path: Path,
    stderr_path: Path,
    final_response_path: Path,
    metadata_path: Path,
    repository_root: Path,
    runner: str = "agy",
    model: str = DEFAULT_MODEL,
    effort: str = "high",
    timeout_seconds: int = 300,
    json_schema: str | None = None,
    require_tool_free: bool = False,
    skill_bundle: Path | None = None,
    expected_expanded_skill: str | None = None,
    expected_invocation: str | None = None,
    settings_file: Path | None = None,
    credential_keychain: Path | None = None,
    credential_keychain_account: str = "antigravity",
    credential_keychain_service: str = "gemini",
    execution_lease: AntigravityExecutionLease | None = None,
    lease_quiet_seconds: float = 0.0,
) -> AntigravityResult:
    _validate_explicit_invocation(
        prompt,
        expected_expanded_skill=expected_expanded_skill,
        expected_invocation=expected_invocation,
    )
    arguments: dict[str, Any] = {
        "project_root": project_root,
        "state_root": state_root,
        "credential_file": credential_file,
        "prompt": prompt,
        "stdout_path": stdout_path,
        "stderr_path": stderr_path,
        "final_response_path": final_response_path,
        "metadata_path": metadata_path,
        "repository_root": repository_root,
        "runner": runner,
        "model": model,
        "effort": effort,
        "timeout_seconds": timeout_seconds,
        "json_schema": json_schema,
        "require_tool_free": require_tool_free,
        "skill_bundle": skill_bundle,
        "expected_expanded_skill": expected_expanded_skill,
        "settings_file": settings_file,
        "credential_keychain": credential_keychain,
        "credential_keychain_account": credential_keychain_account,
        "credential_keychain_service": credential_keychain_service,
    }
    if execution_lease is not None:
        if not execution_lease.active or execution_lease.owner_pid != os.getpid():
            raise ValueError("Antigravity execution lease is inactive or belongs to another process")
        active = _active_antigravity_processes()
        if active:
            raise RuntimeError(f"foreign Antigravity processes prevent an exclusive run: {list(active)}")
        return _run_antigravity_locked(**arguments, execution_lease=execution_lease)
    with antigravity_execution_lease(
        quiet_seconds=lease_quiet_seconds,
        wait_timeout_seconds=lease_quiet_seconds,
    ) as acquired_lease:
        return _run_antigravity_locked(**arguments, execution_lease=acquired_lease)


def run_structured_output_preflight(**kwargs: Any) -> AntigravityResult:
    prompt = (
        "Return only a JSON object with one field named preflight whose value is "
        f'"{PREFLIGHT_RECEIPT}". Do not use tools.'
    )
    result = run_antigravity(
        **kwargs,
        prompt=prompt,
        json_schema=PREFLIGHT_SCHEMA,
        require_tool_free=True,
    )
    errors = list(result.trace_errors)
    if result.structured_output != {"preflight": PREFLIGHT_RECEIPT}:
        errors.append("preflight structured_output does not match the required receipt object")
    updated = AntigravityResult(
        exit_code=result.exit_code,
        conversation_id=result.conversation_id,
        response=result.response,
        structured_output=result.structured_output,
        trace_errors=tuple(errors),
        credential_removed_after_init=result.credential_removed_after_init,
        ambient_brain_unchanged=result.ambient_brain_unchanged,
        ambient_conversation_state_absent=result.ambient_conversation_state_absent,
        process_cleanup=result.process_cleanup,
        expanded_skill_names=result.expanded_skill_names,
    )
    metadata_path = kwargs.get("metadata_path")
    if isinstance(metadata_path, Path) and metadata_path.is_file():
        metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
        metadata["trace_errors"] = list(updated.trace_errors)
        metadata["structured_output_preflight_valid"] = updated.valid
        metadata_path.write_text(f"{json.dumps(metadata, indent=2)}\n", encoding="utf-8")
    return updated
