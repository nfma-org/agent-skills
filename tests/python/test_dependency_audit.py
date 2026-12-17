from __future__ import annotations

import os
import subprocess  # nosec B404 - exercise the workflow in Bash with local stubs.
import unittest
from pathlib import Path

import yaml

WORKFLOW = Path(__file__).resolve().parents[2] / ".github/workflows/dependency-audit.yml"
ALERT = '[{"dependency":{"package":{"name":"example"}}}]'

# Each gh invocation consumes one line of stdin, even inside command substitution.
STUBS = """
gh() {
  local response
  IFS= read -r response || return 1
  printf '%s\\n' "$response"
}
sleep() { echo "delay $1"; }
"""


class DependabotAuditTests(unittest.TestCase):
    def run_check(self, event: str, *responses: str, configured: bool = True) -> subprocess.CompletedProcess[str]:
        job = yaml.safe_load(WORKFLOW.read_text())["jobs"]["dependabot-alerts"]
        step = next(step for step in job["steps"] if step["name"] == "Require no open Dependabot alerts")
        return subprocess.run(  # nosec B603 - fixed repository workflow with no inherited credentials.
            ["/bin/bash", "--noprofile", "--norc", "-c", STUBS + step["run"]],
            env={
                "PATH": os.environ["PATH"],
                "GH_TOKEN": "fixture" if configured else "",
                "GITHUB_EVENT_NAME": event,
                "GITHUB_REPOSITORY": "a/b",
            },
            input="".join(f"{response}\n" for response in responses),
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )

    def test_clean_push_returns_immediately(self) -> None:
        result = self.run_check("push", "[]")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("delay", result.stdout)

    def test_push_rechecks_until_the_graph_catches_up(self) -> None:
        result = self.run_check("push", *([ALERT] * 5), "[]")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.count("delay 30"), 5)
        self.assertIn("No open Dependabot alerts", result.stdout)

    def test_persistent_alerts_fail_after_three_minutes(self) -> None:
        result = self.run_check("push", *([ALERT] * 7), "[]")
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stdout.count("delay 30"), 6)
        self.assertIn("example", result.stderr)

    def test_schedule_and_manual_runs_do_not_retry(self) -> None:
        for event in ("schedule", "workflow_dispatch"):
            with self.subTest(event=event):
                result = self.run_check(event, ALERT, "[]")
                self.assertEqual(result.returncode, 1)
                self.assertNotIn("delay", result.stdout)
                self.assertIn("example", result.stderr)

    def test_api_failure_or_invalid_response_cannot_pass(self) -> None:
        for responses in ((), ("null", "[]"), ("{}", "[]"), ("invalid", "[]")):
            with self.subTest(responses=responses):
                result = self.run_check("push", *responses)
                self.assertNotEqual(result.returncode, 0)
                self.assertNotIn("delay", result.stdout)
                self.assertNotIn("No open Dependabot alerts", result.stdout)

    def test_missing_token_still_reports_an_unchecked_result(self) -> None:
        result = self.run_check("push", configured=False)
        self.assertEqual(result.returncode, 0)
        self.assertIn("::warning::", result.stdout)
        self.assertNotIn("No open Dependabot alerts", result.stdout)
