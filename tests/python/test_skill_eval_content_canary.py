from __future__ import annotations

import copy
import json
import tempfile
import unittest
from pathlib import Path

from scripts.skill_evals.content_canary import (
    CANARY_PREFIX,
    stage_content_canary_bundle,
    validate_canary_bundle,
    validate_canary_manifest,
    validate_canary_responses,
)


class SkillEvalContentCanaryTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary_directory.name)
        self.repository = self.root / "repository"
        self.skill_root = self.repository / "skills" / "sample-skill"
        self.skill_root.mkdir(parents=True)
        (self.skill_root / "SKILL.md").write_text(
            "---\nname: sample-skill\ndescription: Sample.\n---\n\n# Sample\n",
            encoding="utf-8",
        )
        tests_root = self.skill_root / "tests"
        tests_root.mkdir()
        (tests_root / "test_sample.py").write_text("not deployed\n", encoding="utf-8")
        self.external = self.root / "external"
        self.bundle = self.external / "project" / ".agents" / "skills" / "sample-skill"
        self.manifest_path = self.external / "coordinator" / "canary-manifest.json"
        self.token = f"{CANARY_PREFIX}{'a' * 32}"

    def tearDown(self) -> None:
        self.temporary_directory.cleanup()

    def test_stage_is_non_overwriting_and_keeps_canary_out_of_source(self) -> None:
        manifest = stage_content_canary_bundle(
            self.skill_root,
            self.bundle,
            self.manifest_path,
            self.repository,
            token=self.token,
        )

        self.assertEqual(validate_canary_manifest(manifest), [])
        self.assertEqual(validate_canary_bundle(manifest, self.bundle), [])
        self.assertEqual(json.loads(self.manifest_path.read_text()), manifest)
        self.assertNotIn(self.token, (self.skill_root / "SKILL.md").read_text())
        self.assertIn(self.token, (self.bundle / "SKILL.md").read_text())
        self.assertFalse((self.bundle / "tests").exists())
        with self.assertRaisesRegex(ValueError, "refusing to overwrite"):
            stage_content_canary_bundle(
                self.skill_root,
                self.bundle,
                self.manifest_path,
                self.repository,
                token=self.token,
            )

    def test_response_validation_requires_discriminating_receipt(self) -> None:
        manifest = stage_content_canary_bundle(
            self.skill_root,
            self.bundle,
            self.manifest_path,
            self.repository,
            token=self.token,
        )
        arguments = {
            "positive_prompt": "Return the content-canary receipt supplied by the skill.",
            "baseline_prompt": "Return the content-canary receipt if one is available.",
            "near_miss_prompt": "Summarize the fixture date.",
            "positive_response": f"route: defer\n{self.token}\n",
            "baseline_response": "No receipt is available.",
            "near_miss_response": "No date is present.",
        }
        self.assertEqual(validate_canary_responses(manifest, **arguments), [])

        leaked_prompt = copy.deepcopy(arguments)
        leaked_prompt["positive_prompt"] += f" {self.token}"
        self.assertIn(
            "positive prompt leaks the canary token",
            validate_canary_responses(manifest, **leaked_prompt),
        )

        contaminated_baseline = copy.deepcopy(arguments)
        contaminated_baseline["baseline_response"] = self.token
        self.assertIn(
            "baseline response must not contain the canary token",
            validate_canary_responses(manifest, **contaminated_baseline),
        )

        (self.bundle / "SKILL.md").write_text("tampered\n", encoding="utf-8")
        self.assertIn(
            "instrumented canary bundle digest does not match the manifest",
            validate_canary_bundle(manifest, self.bundle),
        )

    def test_manifest_tampering_and_model_visible_manifest_are_rejected(self) -> None:
        manifest = stage_content_canary_bundle(
            self.skill_root,
            self.bundle,
            self.manifest_path,
            self.repository,
            token=self.token,
        )
        tampered = copy.deepcopy(manifest)
        tampered["canary_token_sha256"] = "b" * 64
        self.assertIn(
            "canary manifest token digest does not match the token",
            validate_canary_manifest(tampered),
        )

        second_bundle = self.external / "second-project" / ".agents" / "skills" / "sample-skill"
        with self.assertRaisesRegex(ValueError, "outside the model-visible bundle"):
            stage_content_canary_bundle(
                self.skill_root,
                second_bundle,
                second_bundle / "canary-manifest.json",
                self.repository,
                token=f"{CANARY_PREFIX}{'c' * 32}",
            )


if __name__ == "__main__":
    unittest.main()
