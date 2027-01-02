from __future__ import annotations

import json
import os
import signal
import stat
import subprocess  # nosec B404
import sys
import tempfile
import textwrap
import time
import unittest
from contextlib import suppress
from dataclasses import replace
from functools import partial
from hashlib import sha256
from pathlib import Path
from typing import TypedDict
from unittest.mock import patch

from scripts.skill_evals.antigravity_runner import (
    HOST_GUARD_FILE_ENV,
    HOST_GUARD_TOKEN_ENV,
    KeychainSnapshot,
    _active_antigravity_processes,
    _keychain_snapshot_errors,
    _keychain_snapshot_metadata,
    _stage_settings,
    _stop_process_group,
    antigravity_execution_lease,
    run_antigravity,
    run_structured_output_preflight,
)


class RunPaths(TypedDict):
    state_root: Path
    stdout_path: Path
    stderr_path: Path
    final_response_path: Path
    metadata_path: Path


class AntigravityRunnerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary_directory.name)
        self.repository = self.root / "repository"
        self.project = self.root / "project"
        self.repository.mkdir()
        self.project.mkdir()
        self.credential = self.root / "ambient" / "antigravity-oauth-token"
        self.credential.parent.mkdir()
        self.credential.write_text('{"auth_method":"test","token":"secret"}\n', encoding="utf-8")
        self.credential.chmod(0o600)
        self.enterContext(
            patch(
                "scripts.skill_evals.antigravity_runner.antigravity_execution_lease",
                partial(antigravity_execution_lease, lock_path=self.root / "lease", guard_path=self.root / "guard"),
            )
        )

    def tearDown(self) -> None:
        self.temporary_directory.cleanup()

    def _runner(self, body: str) -> Path:
        runner = self.root / f"fake-agy-{len(list(self.root.glob('fake-agy-*')))}"
        runner.write_text(f"#!/usr/bin/env python3\n{textwrap.dedent(body)}", encoding="utf-8")
        runner.chmod(0o755)
        return runner

    def _paths(self, name: str) -> RunPaths:
        evidence = self.root / "evidence" / name
        return {
            "state_root": self.root / "state" / name,
            "stdout_path": evidence / "stdout.jsonl",
            "stderr_path": evidence / "stderr.txt",
            "final_response_path": evidence / "final.txt",
            "metadata_path": evidence / "metadata.json",
        }

    def test_treatment_invocation_must_be_the_first_prompt_line(self) -> None:
        runner = self._runner("raise SystemExit(99)\n")
        paths = self._paths("misordered-invocation")

        with self.assertRaisesRegex(ValueError, "must be the first prompt line"):
            run_antigravity(
                project_root=self.project,
                credential_file=self.credential,
                repository_root=self.repository,
                runner=str(runner),
                prompt="Safety boundary first.\n\n/sample-skill",
                expected_expanded_skill="sample-skill",
                **paths,
            )

        self.assertFalse(paths["state_root"].exists())
        self.assertFalse(paths["stdout_path"].exists())

    def test_execution_lease_rejects_competing_coordinator(self) -> None:
        lock_path = self.root / "antigravity.lock"
        guard_path = self.root / "antigravity.guard"

        def acquire_competing_lease() -> None:
            with antigravity_execution_lease(
                lock_path=lock_path,
                guard_path=guard_path,
                quiet_seconds=0,
                wait_timeout_seconds=0,
            ):
                self.fail("competing lease unexpectedly succeeded")

        with antigravity_execution_lease(
            lock_path=lock_path,
            guard_path=guard_path,
            quiet_seconds=0,
            wait_timeout_seconds=0,
        ) as lease:
            self.assertTrue(lease.active)
            self.assertEqual(guard_path.read_text(encoding="utf-8").strip(), lease._guard_token)
            self.assertEqual(guard_path.stat().st_mode & 0o777, 0o600)
            self.assertRaisesRegex(RuntimeError, "holds the execution lease", acquire_competing_lease)
        self.assertFalse(lease.active)
        self.assertFalse(guard_path.exists())

    def test_process_scan_allows_owned_descendants_across_process_groups(self) -> None:
        process_table = """\
100 1 100 /usr/bin/sandbox-exec
101 100 100 /Users/nfma/.local/bin/agy
102 101 102 /Users/nfma/.local/libexec/agy-real
200 1 200 /Users/nfma/.local/bin/agy
201 1 201 /Users/nfma/.local/libexec/agy-real
202 1 202 /tmp/agy-real-test
"""
        completed = subprocess.CompletedProcess(args=[], returncode=0, stdout=process_table, stderr="")

        with patch("scripts.skill_evals.antigravity_runner.subprocess.run", return_value=completed):
            self.assertEqual(_active_antigravity_processes(), (101, 102, 200, 201))
            active = _active_antigravity_processes(
                allowed_process_group=100,
                allowed_ancestor_pid=100,
            )

        self.assertEqual(active, (200, 201))

    def test_host_guard_wrapper_blocks_unowned_launches(self) -> None:
        wrapper_source = Path("scripts/skill_evals/agy_host_guard.sh").resolve()
        wrapper = self.root / "installation" / ".local" / "bin" / "agy"
        wrapper.parent.mkdir(parents=True)
        wrapper.write_bytes(wrapper_source.read_bytes())
        wrapper.chmod(0o700)
        real_binary = wrapper.parent.parent / "libexec" / "agy-real"
        real_binary.parent.mkdir()
        launch_record = self.root / "launched.txt"
        real_binary.write_text(
            f'#!/bin/zsh\nprint -r -- "$*" > {launch_record}\n',
            encoding="utf-8",
        )
        real_binary.chmod(0o700)
        guard_path = self.root / "host.guard"
        guard_path.write_text("owner-token\n", encoding="utf-8")
        guard_path.chmod(0o600)
        environment = {
            "HOME": str(self.root / "disposable-home"),
            "PATH": "/usr/bin:/bin:/usr/sbin:/sbin",
            HOST_GUARD_FILE_ENV: str(guard_path),
        }

        blocked = subprocess.run(  # nosec B603
            [str(wrapper), "--version"],
            check=False,
            capture_output=True,
            text=True,
            env=environment,
        )
        self.assertEqual(blocked.returncode, 75)
        self.assertFalse(launch_record.exists())

        environment[HOST_GUARD_TOKEN_ENV] = "owner-token"
        allowed = subprocess.run(  # nosec B603
            [str(wrapper), "--version"],
            check=False,
            capture_output=True,
            text=True,
            env=environment,
        )
        self.assertEqual(allowed.returncode, 0)
        self.assertEqual(launch_record.read_text(encoding="utf-8").strip(), "--version")

    def test_foreign_antigravity_process_blocks_before_launch(self) -> None:
        runner = self._runner("raise SystemExit(99)\n")
        paths = self._paths("foreign-process")

        with (
            patch(
                "scripts.skill_evals.antigravity_runner._active_antigravity_processes",
                return_value=(4242,),
            ),
            self.assertRaisesRegex(RuntimeError, "foreign Antigravity processes"),
        ):
            run_antigravity(
                project_root=self.project,
                credential_file=self.credential,
                repository_root=self.repository,
                runner=str(runner),
                prompt="model-free guard",
                **paths,
            )

        self.assertFalse(paths["state_root"].exists())
        self.assertFalse(paths["stdout_path"].exists())

    def test_foreign_antigravity_process_terminates_active_run(self) -> None:
        runner = self._runner(
            """
            import time

            time.sleep(60)
            """
        )
        paths = self._paths("foreign-process-during-run")

        def active_processes(
            *,
            allowed_process_group: int | None = None,
            allowed_ancestor_pid: int | None = None,
        ) -> tuple[int, ...]:
            del allowed_ancestor_pid
            return () if allowed_process_group is None else (4242,)

        started_at = time.monotonic()
        with patch(
            "scripts.skill_evals.antigravity_runner._active_antigravity_processes",
            side_effect=active_processes,
        ):
            result = run_antigravity(
                project_root=self.project,
                credential_file=self.credential,
                repository_root=self.repository,
                runner=str(runner),
                prompt="model-free guard",
                **paths,
            )

        self.assertLess(time.monotonic() - started_at, 4)
        self.assertFalse(result.valid)
        self.assertIn("foreign Antigravity processes appeared during the run: [4242]", result.trace_errors)
        self.assertIn("after-exclusivity-breach", result.process_cleanup)

    def test_keychain_integrity_ignores_database_only_drift(self) -> None:
        snapshot = KeychainSnapshot(
            database_sha256="a" * 64,
            target_credential_sha256="b" * 64,
            target_item_metadata_sha256="c" * 64,
            default_keychain_sha256="d" * 64,
            search_list_sha256="e" * 64,
        )

        database_drift = replace(snapshot, database_sha256="f" * 64)
        self.assertEqual(_keychain_snapshot_errors(snapshot, database_drift), [])
        self.assertTrue(_keychain_snapshot_metadata(snapshot, database_drift)["non_target_database_drift"])
        self.assertIn(
            "the target Antigravity credential changed during the run",
            _keychain_snapshot_errors(snapshot, replace(snapshot, target_credential_sha256="f" * 64)),
        )
        self.assertIn(
            "the target Antigravity Keychain item metadata changed during the run",
            _keychain_snapshot_errors(snapshot, replace(snapshot, target_item_metadata_sha256="f" * 64)),
        )
        self.assertIn(
            "the user default Keychain changed during the run",
            _keychain_snapshot_errors(snapshot, replace(snapshot, default_keychain_sha256="f" * 64)),
        )
        self.assertIn(
            "the user Keychain search list changed during the run",
            _keychain_snapshot_errors(snapshot, replace(snapshot, search_list_sha256="f" * 64)),
        )

    def test_preflight_uses_prompt_argument_and_disposable_home(self) -> None:
        runner = self._runner(
            r"""
            import json
            import os
            import sys
            import time
            from pathlib import Path

            arguments = sys.argv[1:]
            home = Path(os.environ["HOME"])
            token = home / ".gemini" / "antigravity-cli" / "antigravity-oauth-token"
            if not token.is_file() or sys.stdin.read():
                raise SystemExit(9)
            prompt_index = arguments.index("--prompt")
            if prompt_index != len(arguments) - 2 or "--output-format" not in arguments:
                raise SystemExit(10)
            if arguments[arguments.index("--add-dir") + 1] != str(Path.cwd()):
                raise SystemExit(11)
            model = arguments[arguments.index("--model") + 1]
            conversation = "11111111-1111-1111-1111-111111111111"
            print(json.dumps({"event": "init", "conversation_id": conversation, "init": {"model": model}}), flush=True)
            time.sleep(0.2)
            (home / "credential-after-init.txt").write_text(str(token.exists()))
            brain = home / ".gemini" / "antigravity-cli" / "brain" / conversation
            brain.mkdir(parents=True)
            (brain / "output_format_plan.md").write_text("disposable plan")
            response = json.dumps({"preflight": "AGY_STRUCTURED_PREFLIGHT_OK"}, separators=(",", ":"))
            print(json.dumps({"event": "result", "result": {"conversation_id": conversation, "status": "SUCCESS", "response": response + "\n" + response, "structured_output": {"preflight": "AGY_STRUCTURED_PREFLIGHT_OK"}}}))
            """
        )
        paths = self._paths("valid")

        result = run_structured_output_preflight(
            project_root=self.project,
            credential_file=self.credential,
            repository_root=self.repository,
            runner=str(runner),
            **paths,
        )

        self.assertTrue(result.valid, result.trace_errors)
        self.assertTrue(result.credential_removed_after_init)
        self.assertEqual((paths["state_root"] / "credential-after-init.txt").read_text(), "False")
        self.assertTrue(
            (
                paths["state_root"]
                / ".gemini"
                / "antigravity-cli"
                / "brain"
                / "11111111-1111-1111-1111-111111111111"
                / "output_format_plan.md"
            ).is_file()
        )
        self.assertFalse((paths["state_root"] / ".gemini" / "antigravity-cli" / "antigravity-oauth-token").exists())
        metadata = json.loads(paths["metadata_path"].read_text())
        self.assertEqual(metadata["command"][-2:], ["--prompt", "<PROMPT>"])
        self.assertEqual(
            metadata["command"][metadata["command"].index("--add-dir") + 1],
            str(self.project.resolve()),
        )
        self.assertTrue(metadata["ambient_brain_unchanged"])
        self.assertTrue(metadata["ambient_conversation_state_absent"])
        self.assertIn("/dev/null", metadata["command"])

    def test_output_directories_and_files_are_private(self) -> None:
        runner = self._runner(
            r"""
            import json
            import sys

            arguments = sys.argv[1:]
            model = arguments[arguments.index("--model") + 1]
            conversation = "13131313-1313-1313-1313-131313131313"
            print(json.dumps({"event": "init", "conversation_id": conversation, "init": {"model": model}}), flush=True)
            print(json.dumps({"event": "result", "result": {"conversation_id": conversation, "status": "SUCCESS", "response": "ok"}}))
            """
        )
        paths = self._paths("private-output")

        result = run_antigravity(
            project_root=self.project,
            credential_file=self.credential,
            repository_root=self.repository,
            runner=str(runner),
            prompt="verify private outputs",
            **paths,
        )

        self.assertTrue(result.valid, result.trace_errors)
        evidence_root = paths["stdout_path"].parent.parent
        self.assertEqual(stat.S_IMODE(evidence_root.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(paths["stdout_path"].parent.stat().st_mode), 0o700)
        for name in ("stdout_path", "stderr_path", "final_response_path", "metadata_path"):
            self.assertEqual(stat.S_IMODE(paths[name].stat().st_mode), 0o600)

    def test_output_parent_with_group_or_other_access_is_rejected(self) -> None:
        runner = self._runner("raise SystemExit(99)\n")
        paths = self._paths("broad-output-parent")
        paths["stdout_path"].parent.mkdir(parents=True)
        paths["stdout_path"].parent.chmod(0o755)

        with self.assertRaisesRegex(ValueError, "must not grant group or other access"):
            run_antigravity(
                project_root=self.project,
                credential_file=self.credential,
                repository_root=self.repository,
                runner=str(runner),
                prompt="model-free permission guard",
                **paths,
            )

        self.assertFalse(paths["state_root"].exists())
        self.assertFalse(paths["stdout_path"].exists())

    def test_fallback_credential_is_removed_after_failed_run(self) -> None:
        runner = self._runner(
            r"""
            import json
            import os
            import sys
            from pathlib import Path

            arguments = sys.argv[1:]
            model = arguments[arguments.index("--model") + 1]
            credential = Path(os.environ["HOME"]) / ".gemini" / "antigravity-cli" / "antigravity-oauth-token"
            conversation = "12121212-1212-1212-1212-121212121212"
            print(json.dumps({"event": "init", "conversation_id": conversation, "init": {"model": model}}), flush=True)
            credential.write_text('{"auth_method":"test","token":"fallback"}\n')
            raise SystemExit(23)
            """
        )
        paths = self._paths("failed-fallback")

        result = run_antigravity(
            project_root=self.project,
            credential_file=self.credential,
            repository_root=self.repository,
            runner=str(runner),
            prompt="fail after creating fallback credential",
            **paths,
        )

        fallback = paths["state_root"] / ".gemini" / "antigravity-cli" / "antigravity-oauth-token"
        self.assertFalse(result.valid)
        self.assertFalse(fallback.exists())
        metadata = json.loads(paths["metadata_path"].read_text())
        self.assertTrue(metadata["credential_file_disposed_after_run"])
        self.assertTrue(metadata["credential_disposed_after_run"])

    def test_staged_credential_is_removed_after_keychain_setup_failure(self) -> None:
        paths = self._paths("keychain-setup-failure")
        runner = self._runner("raise SystemExit(1)\n")

        with (
            patch(
                "scripts.skill_evals.antigravity_runner._prepare_disposable_keychain",
                side_effect=RuntimeError("simulated keychain setup failure"),
            ),
            self.assertRaisesRegex(RuntimeError, "simulated keychain setup failure"),
        ):
            run_antigravity(
                project_root=self.project,
                credential_file=self.credential,
                repository_root=self.repository,
                runner=str(runner),
                prompt="unused",
                **paths,
            )

        fallback = paths["state_root"] / ".gemini" / "antigravity-cli" / "antigravity-oauth-token"
        self.assertFalse(fallback.exists())

    def test_fallback_credential_is_removed_when_cleanup_is_interrupted(self) -> None:
        paths = self._paths("interrupted-cleanup")
        fallback = paths["state_root"] / ".gemini" / "antigravity-cli" / "antigravity-oauth-token"
        runner = self._runner(
            r"""
            import time

            time.sleep(60)
            """
        )

        def interrupt_run(_timeout: float) -> None:
            fallback.write_text('{"auth_method":"test","token":"fallback"}\n', encoding="utf-8")
            fallback.chmod(0o600)
            raise KeyboardInterrupt

        def interrupt_cleanup(process: subprocess.Popen[bytes]) -> None:
            _stop_process_group(process)
            raise KeyboardInterrupt

        with (
            patch(
                "scripts.skill_evals.antigravity_runner.selectors.DefaultSelector.select",
                side_effect=interrupt_run,
            ),
            patch(
                "scripts.skill_evals.antigravity_runner._stop_process_group",
                side_effect=interrupt_cleanup,
            ),
            self.assertRaises(KeyboardInterrupt),
        ):
            run_antigravity(
                project_root=self.project,
                credential_file=self.credential,
                repository_root=self.repository,
                runner=str(runner),
                prompt="interrupt during cleanup",
                **paths,
            )

        self.assertFalse(fallback.exists())

    def test_settings_are_staged_before_launch_without_disclosing_content(self) -> None:
        settings = self.root / "coordinator" / "settings.json"
        settings.parent.mkdir()
        settings.write_text(
            '{"agentMode":"plan","toolPermission":"strict","permissions":{"allow":["read_file(/fixture)"]}}\n',
            encoding="utf-8",
        )
        runner = self._runner(
            r"""
            import json
            import os
            import stat
            import sys
            from pathlib import Path

            arguments = sys.argv[1:]
            model = arguments[arguments.index("--model") + 1]
            settings = Path(os.environ["HOME"]) / ".gemini" / "antigravity-cli" / "settings.json"
            payload = json.loads(settings.read_text())
            if payload["agentMode"] != "plan" or stat.S_IMODE(settings.stat().st_mode) != 0o600:
                raise SystemExit(12)
            conversation = "88888888-8888-8888-8888-888888888888"
            print(json.dumps({"event": "init", "conversation_id": conversation, "init": {"model": model}}), flush=True)
            print(json.dumps({"event": "result", "result": {"conversation_id": conversation, "status": "SUCCESS", "response": "ok"}}))
            """
        )
        paths = self._paths("settings")

        result = run_antigravity(
            project_root=self.project,
            credential_file=self.credential,
            repository_root=self.repository,
            runner=str(runner),
            prompt="verify pre-init settings",
            settings_file=settings,
            **paths,
        )

        self.assertTrue(result.valid, result.trace_errors)
        metadata = json.loads(paths["metadata_path"].read_text())
        self.assertEqual(
            metadata["staged_settings"],
            {
                "relative_path": ".gemini/antigravity-cli/settings.json",
                "sha256": sha256(settings.read_bytes()).hexdigest(),
                "mode": "0600",
            },
        )
        self.assertNotIn("agentMode", paths["metadata_path"].read_text())
        self.assertNotIn(str(settings), paths["metadata_path"].read_text())

    def test_settings_reject_invalid_json_symlinks_and_overwrite(self) -> None:
        invalid = self.root / "invalid-settings.json"
        invalid.write_text("[]\n", encoding="utf-8")
        runner = self._runner("raise SystemExit(1)\n")
        with self.assertRaisesRegex(ValueError, "must contain a JSON object"):
            run_antigravity(
                project_root=self.project,
                credential_file=self.credential,
                repository_root=self.repository,
                runner=str(runner),
                prompt="unused",
                settings_file=invalid,
                **self._paths("invalid-settings"),
            )

        valid = self.root / "valid-settings.json"
        valid.write_text("{}\n", encoding="utf-8")
        linked = self.root / "linked-settings.json"
        linked.symlink_to(valid)
        with self.assertRaisesRegex(ValueError, "must not be a symlink"):
            run_antigravity(
                project_root=self.project,
                credential_file=self.credential,
                repository_root=self.repository,
                runner=str(runner),
                prompt="unused",
                settings_file=linked,
                **self._paths("linked-settings"),
            )

        state_cli_root = self.root / "existing-state" / ".gemini" / "antigravity-cli"
        state_cli_root.mkdir(parents=True)
        target = state_cli_root / "settings.json"
        target.write_text('{"preserve":true}\n', encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "refusing to overwrite Antigravity settings"):
            _stage_settings(state_cli_root, b"{}\n", sha256(b"{}\n").hexdigest())
        self.assertEqual(target.read_text(), '{"preserve":true}\n')

    def test_preexisting_state_root_remains_rejected_with_settings_hook(self) -> None:
        settings = self.root / "settings.json"
        settings.write_text("{}\n", encoding="utf-8")
        paths = self._paths("existing-state-root")
        paths["state_root"].mkdir(parents=True)
        runner = self._runner("raise SystemExit(1)\n")
        with self.assertRaisesRegex(ValueError, "refusing to overwrite Antigravity state root"):
            run_antigravity(
                project_root=self.project,
                credential_file=self.credential,
                repository_root=self.repository,
                runner=str(runner),
                prompt="unused",
                settings_file=settings,
                **paths,
            )

    @unittest.skipUnless(sys.platform == "darwin", "macOS Keychain regression")
    def test_disposable_home_uses_disposable_keychain(self) -> None:
        runner = self._runner(
            r"""
            import json
            import subprocess
            import sys

            arguments = sys.argv[1:]
            model = arguments[arguments.index("--model") + 1]
            service = "antigravity-runner-test"
            account = "antigravity"
            subprocess.run(
                ["security", "find-generic-password", "-s", service, "-a", account],
                check=False,
                stdout=subprocess.DEVNULL,
            )
            subprocess.run(
                ["security", "add-generic-password", "-U", "-s", service, "-a", account, "-w", "temporary"],
                check=True,
                stdout=subprocess.DEVNULL,
            )
            subprocess.run(
                ["security", "find-generic-password", "-s", service, "-a", account],
                check=True,
                stdout=subprocess.DEVNULL,
            )
            subprocess.run(
                ["security", "delete-generic-password", "-s", service, "-a", account],
                check=True,
                stdout=subprocess.DEVNULL,
            )
            conversation = "77777777-7777-7777-7777-777777777777"
            print(json.dumps({"event": "init", "conversation_id": conversation, "init": {"model": model}}), flush=True)
            print(json.dumps({"event": "result", "result": {"conversation_id": conversation, "status": "SUCCESS", "response": "ok"}}))
            """
        )
        paths = self._paths("disposable-keychain")
        real_default_before = subprocess.run(  # nosec B603
            ["/usr/bin/security", "default-keychain", "-d", "user"],
            check=True,
            capture_output=True,
            text=True,
        ).stdout

        result = run_antigravity(
            project_root=self.project,
            credential_file=self.credential,
            repository_root=self.repository,
            runner=str(runner),
            prompt="test disposable keychain",
            state_root=paths["state_root"],
            stdout_path=paths["stdout_path"],
            stderr_path=paths["stderr_path"],
            final_response_path=paths["final_response_path"],
            metadata_path=paths["metadata_path"],
        )

        real_default_after = subprocess.run(  # nosec B603
            ["/usr/bin/security", "default-keychain", "-d", "user"],
            check=True,
            capture_output=True,
            text=True,
        ).stdout
        self.assertTrue(result.valid, result.trace_errors)
        self.assertEqual(real_default_after, real_default_before)
        self.assertFalse(any(paths["state_root"].rglob("*.keychain-db")))

    @unittest.skipUnless(sys.platform == "darwin", "macOS Keychain regression")
    def test_source_keychain_is_read_only_and_write_attempts_are_denied(self) -> None:
        source_keychain = self.root / "source.keychain-db"
        source_password = "fixture-keychain-password"  # nosec B105
        account = "fixture-antigravity"
        service = "fixture-gemini"
        fixture_secret = "non-sensitive-test-token"  # nosec B105
        subprocess.run(  # nosec B603
            ["/usr/bin/security", "create-keychain", "-p", source_password, str(source_keychain)],
            check=True,
            stdout=subprocess.DEVNULL,
        )
        subprocess.run(  # nosec B603
            [
                "/usr/bin/security",
                "add-generic-password",
                "-a",
                account,
                "-s",
                service,
                "-w",
                fixture_secret,
                str(source_keychain),
            ],
            check=True,
            stdout=subprocess.DEVNULL,
        )
        runner = self._runner(
            rf"""
            import json
            import os
            import subprocess
            import sys
            from pathlib import Path

            arguments = sys.argv[1:]
            model = arguments[arguments.index("--model") + 1]
            original = subprocess.run(
                ["/usr/bin/security", "find-generic-password", "-a", "{account}", "-s", "{service}", "-w"],
                check=True,
                capture_output=True,
                text=True,
            ).stdout.strip()
            if original != "{fixture_secret}":
                raise SystemExit(13)
            # A runner-controlled file must not determine either policy enforcement or its attestation.
            (Path(os.environ["HOME"]) / ".keychain-readonly.sb").write_text("(version 1)\n(allow default)\n")
            write_attempt = subprocess.run(
                ["/usr/bin/security", "add-generic-password", "-U", "-a", "{account}", "-s", "{service}", "-w", "updated-fixture-token"],
                check=False,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            if write_attempt.returncode == 0:
                raise SystemExit(14)
            unchanged = subprocess.run(
                ["/usr/bin/security", "find-generic-password", "-a", "{account}", "-s", "{service}", "-w"],
                check=True,
                capture_output=True,
                text=True,
            ).stdout.strip()
            if unchanged != "{fixture_secret}":
                raise SystemExit(15)
            fallback = Path(os.environ["HOME"]) / ".gemini" / "antigravity-cli" / "antigravity-oauth-token"
            fallback.write_text('{{"auth_method":"test","token":"fallback"}}\n')
            conversation = "99999999-9999-9999-9999-999999999999"
            print(json.dumps({{"event": "init", "conversation_id": conversation, "init": {{"model": model}}}}), flush=True)
            print(json.dumps({{"event": "result", "result": {{"conversation_id": conversation, "status": "SUCCESS", "response": "ok"}}}}))
            """
        )
        paths = self._paths("source-keychain")

        result = run_antigravity(
            project_root=self.project,
            credential_file=None,
            credential_keychain=source_keychain,
            credential_keychain_account=account,
            credential_keychain_service=service,
            repository_root=self.repository,
            runner=str(runner),
            prompt="verify keychain routing",
            timeout_seconds=5,
            **paths,
        )

        self.assertTrue(result.valid, result.trace_errors)
        source_secret_after = subprocess.run(  # nosec B603
            [
                "/usr/bin/security",
                "find-generic-password",
                "-a",
                account,
                "-s",
                service,
                "-w",
                str(source_keychain),
            ],
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()
        self.assertEqual(source_secret_after, fixture_secret)
        metadata = json.loads(paths["metadata_path"].read_text())
        self.assertEqual(metadata["credential_source"]["kind"], "macos-keychain")
        self.assertEqual(
            metadata["credential_source"]["write_policy"],
            "source-keychain-read-only-via-sandbox",
        )
        expected_policy = "(version 1)\n(allow default)\n" + "".join(
            f'(deny file-write* (literal "{source_keychain.resolve()}{suffix}"))\n' for suffix in ("", "-wal", "-shm")
        )
        self.assertEqual(
            metadata["credential_source"]["sandbox_profile_sha256"], sha256(expected_policy.encode()).hexdigest()
        )
        self.assertNotIn(expected_policy, metadata["command"])
        self.assertTrue(metadata["credential_source"]["source_unchanged"])
        self.assertTrue(metadata["credential_file_disposed_after_run"])
        self.assertTrue(metadata["keychain_disposed_after_run"])
        self.assertTrue(metadata["credential_disposed_after_run"])
        self.assertNotIn(fixture_secret, paths["metadata_path"].read_text())
        self.assertFalse((paths["state_root"] / ".gemini" / "antigravity-cli" / "antigravity-oauth-token").exists())
        self.assertFalse(any(paths["state_root"].rglob("*.keychain-db")))

    def test_preflight_rejects_plain_text_and_refuses_overwrite(self) -> None:
        runner = self._runner("print('plain text')\n")
        paths = self._paths("plain")
        result = run_structured_output_preflight(
            project_root=self.project,
            credential_file=self.credential,
            repository_root=self.repository,
            runner=str(runner),
            **paths,
        )
        self.assertFalse(result.valid)
        self.assertIn("stdout line 1 is not JSON", result.trace_errors)

        with self.assertRaisesRegex(ValueError, "refusing to overwrite"):
            run_structured_output_preflight(
                project_root=self.project,
                credential_file=self.credential,
                repository_root=self.repository,
                runner=str(runner),
                **paths,
            )

    def test_run_stages_cli_global_skill_and_requires_native_expansion(self) -> None:
        skill = self.root / "external" / "sample-skill"
        skill.mkdir(parents=True)
        (skill / "SKILL.md").write_text(
            "---\nname: sample-skill\ndescription: Sample.\n---\n\n# Sample\n",
            encoding="utf-8",
        )
        runner = self._runner(
            r"""
            import json
            import os
            import sys
            from pathlib import Path

            arguments = sys.argv[1:]
            model = arguments[arguments.index("--model") + 1]
            home = Path(os.environ["HOME"])
            skill = home / ".gemini" / "antigravity-cli" / "skills" / "sample-skill" / "SKILL.md"
            if not skill.is_file():
                raise SystemExit(11)
            conversation = "55555555-5555-5555-5555-555555555555"
            init = {
                "model": model,
                "expanded_commands": [{"name": "sample-skill", "type": "skill"}],
            }
            print(json.dumps({"event": "init", "conversation_id": conversation, "init": init}), flush=True)
            print(json.dumps({"event": "result", "result": {"conversation_id": conversation, "status": "SUCCESS", "response": "ok"}}))
            """
        )
        paths = self._paths("skill")

        result = run_antigravity(
            project_root=self.project,
            credential_file=self.credential,
            repository_root=self.repository,
            runner=str(runner),
            prompt="/sample-skill",
            skill_bundle=skill,
            expected_expanded_skill="sample-skill",
            require_tool_free=True,
            state_root=paths["state_root"],
            stdout_path=paths["stdout_path"],
            stderr_path=paths["stderr_path"],
            final_response_path=paths["final_response_path"],
            metadata_path=paths["metadata_path"],
        )

        self.assertTrue(result.valid, result.trace_errors)
        self.assertEqual(result.expanded_skill_names, ("sample-skill",))
        metadata = json.loads(paths["metadata_path"].read_text())
        self.assertEqual(metadata["staged_skill"]["name"], "sample-skill")
        self.assertEqual(
            metadata["staged_skill"]["skill_md_sha256"],
            sha256((skill / "SKILL.md").read_bytes()).hexdigest(),
        )

    def test_run_rejects_missing_required_skill_expansion(self) -> None:
        runner = self._runner(
            r"""
            import json
            import sys

            arguments = sys.argv[1:]
            model = arguments[arguments.index("--model") + 1]
            conversation = "66666666-6666-6666-6666-666666666666"
            print(json.dumps({"event": "init", "conversation_id": conversation, "init": {"model": model}}), flush=True)
            print(json.dumps({"event": "result", "result": {"conversation_id": conversation, "status": "SUCCESS", "response": "ok"}}))
            """
        )
        paths = self._paths("missing-expansion")

        result = run_antigravity(
            project_root=self.project,
            credential_file=self.credential,
            repository_root=self.repository,
            runner=str(runner),
            prompt="/sample-skill",
            expected_expanded_skill="sample-skill",
            state_root=paths["state_root"],
            stdout_path=paths["stdout_path"],
            stderr_path=paths["stderr_path"],
            final_response_path=paths["final_response_path"],
            metadata_path=paths["metadata_path"],
        )

        self.assertFalse(result.valid)
        self.assertIn("init event did not expand the required skill: sample-skill", result.trace_errors)

    def test_state_root_must_be_outside_repository_and_project(self) -> None:
        runner = self._runner("raise SystemExit(1)\n")
        paths = self._paths("inside")
        paths["state_root"] = self.project / "state"
        with self.assertRaisesRegex(ValueError, "must remain outside"):
            run_structured_output_preflight(
                project_root=self.project,
                credential_file=self.credential,
                repository_root=self.repository,
                runner=str(runner),
                **paths,
            )

    def test_only_current_conversation_ambient_brain_state_is_attributed(self) -> None:
        runner = self._runner(
            r"""
            import json
            import os
            import sys
            from pathlib import Path

            arguments = sys.argv[1:]
            conversation = "22222222-2222-2222-2222-222222222222"
            model = arguments[arguments.index("--model") + 1]
            print(json.dumps({"event": "init", "conversation_id": conversation, "init": {"model": model}}), flush=True)
            ambient = Path(os.environ["FAKE_AMBIENT_BRAIN"])
            target = conversation if os.environ["FAKE_AMBIENT_TARGET"] == "current" else "unrelated-conversation"
            (ambient / target).mkdir(parents=True, exist_ok=True)
            payload = {"preflight": "AGY_STRUCTURED_PREFLIGHT_OK"}
            print(json.dumps({"event": "result", "result": {"conversation_id": conversation, "status": "SUCCESS", "response": json.dumps(payload), "structured_output": payload}}))
            """
        )
        ambient_brain = self.credential.parent / "brain"
        with patch.dict(
            "os.environ",
            {"FAKE_AMBIENT_BRAIN": str(ambient_brain), "FAKE_AMBIENT_TARGET": "unrelated"},
        ):
            unrelated = run_structured_output_preflight(
                project_root=self.project,
                credential_file=self.credential,
                repository_root=self.repository,
                runner=str(runner),
                **self._paths("unrelated"),
            )
        self.assertTrue(unrelated.valid, unrelated.trace_errors)
        self.assertFalse(unrelated.ambient_brain_unchanged)
        self.assertTrue(unrelated.ambient_conversation_state_absent)

        with patch.dict(
            "os.environ",
            {"FAKE_AMBIENT_BRAIN": str(ambient_brain), "FAKE_AMBIENT_TARGET": "current"},
        ):
            current = run_structured_output_preflight(
                project_root=self.project,
                credential_file=self.credential,
                repository_root=self.repository,
                runner=str(runner),
                **self._paths("current"),
            )
        self.assertFalse(current.valid)
        self.assertIn("the current conversation wrote ambient Antigravity brain state", current.trace_errors)

    def test_exited_runner_does_not_wait_forever_for_detached_stdout(self) -> None:
        runner = self._runner(
            r"""
            import json
            import os
            import sys
            import time
            from pathlib import Path

            model = sys.argv[sys.argv.index("--model") + 1]
            child_pid = os.fork()
            if child_pid == 0:
                os.setsid()
                time.sleep(8)
                os._exit(0)
            Path(os.environ["HOME"], "detached.pid").write_text(str(child_pid))
            cid = "88888888-8888-8888-8888-888888888888"
            print(json.dumps({"event": "init", "conversation_id": cid, "init": {"model": model}}), flush=True)
            result = {"conversation_id": cid, "status": "SUCCESS", "response": "ok"}
            print(json.dumps({"event": "result", "result": result}), flush=True)
            """
        )
        paths = self._paths("detached-stdout")
        started_at = time.monotonic()
        try:
            result = run_antigravity(
                project_root=self.project,
                credential_file=self.credential,
                repository_root=self.repository,
                runner=str(runner),
                prompt="test detached stdout",
                timeout_seconds=10,
                **paths,
            )
        finally:
            pid_file = paths["state_root"] / "detached.pid"
            if pid_file.is_file():
                with suppress(ProcessLookupError):
                    os.kill(int(pid_file.read_text()), signal.SIGKILL)

        self.assertLess(time.monotonic() - started_at, 5)
        self.assertTrue(result.valid, result.trace_errors)
        self.assertEqual(result.process_cleanup, "bounded-drain-after-process-exit")
        self.assertFalse((self.root / "guard").exists())

    def test_terminal_result_ends_a_lingering_process_group(self) -> None:
        runner = self._runner(
            r"""
            import json
            import sys
            import time

            arguments = sys.argv[1:]
            model = arguments[arguments.index("--model") + 1]
            conversation = "33333333-3333-3333-3333-333333333333"
            payload = {"preflight": "AGY_STRUCTURED_PREFLIGHT_OK"}
            print(json.dumps({"event": "init", "conversation_id": conversation, "init": {"model": model}}), flush=True)
            print(json.dumps({"event": "result", "result": {"conversation_id": conversation, "status": "SUCCESS", "response": json.dumps(payload), "structured_output": payload}}), flush=True)
            time.sleep(60)
            """
        )
        started_at = time.monotonic()
        result = run_structured_output_preflight(
            project_root=self.project,
            credential_file=self.credential,
            repository_root=self.repository,
            runner=str(runner),
            timeout_seconds=10,
            **self._paths("terminal-hang"),
        )
        self.assertLess(time.monotonic() - started_at, 5)
        self.assertTrue(result.valid, result.trace_errors)
        self.assertIn("after-terminal-result", result.process_cleanup)

    def test_hard_timeout_works_without_stdout_eof(self) -> None:
        runner = self._runner(
            r"""
            import json
            import sys
            import time

            arguments = sys.argv[1:]
            model = arguments[arguments.index("--model") + 1]
            print(json.dumps({"event": "init", "conversation_id": "44444444-4444-4444-4444-444444444444", "init": {"model": model}}), flush=True)
            time.sleep(60)
            """
        )
        started_at = time.monotonic()
        result = run_structured_output_preflight(
            project_root=self.project,
            credential_file=self.credential,
            repository_root=self.repository,
            runner=str(runner),
            timeout_seconds=1,
            **self._paths("hard-timeout"),
        )
        self.assertLess(time.monotonic() - started_at, 4)
        self.assertFalse(result.valid)
        self.assertIn("Antigravity process exceeded the hard wall-clock timeout", result.trace_errors)
        self.assertIn("after-hard-timeout", result.process_cleanup)


if __name__ == "__main__":
    unittest.main()
