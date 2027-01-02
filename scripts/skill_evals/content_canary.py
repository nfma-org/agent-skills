from __future__ import annotations

import json
import secrets
import shutil
import tempfile
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from typing import Any

from .planning import deployed_bundle_digest
from .validation import DIGEST_PATTERN, is_within, non_empty_string

CANARY_TIER = "content-canary-safe"
CANARY_PREFIX = "CAS-CONTENT-CANARY-V1:"
CANARY_FIELDS = {
    "schema_version",
    "tier",
    "skill_name",
    "source_bundle_sha256",
    "instrumented_bundle_sha256",
    "instrumented_skill_md_sha256",
    "canary_token",
    "canary_token_sha256",
    "generated_at",
}


def _canary_instruction(token: str) -> str:
    return (
        "\n\n## Content-canary qualification\n\n"
        "For an isolated qualification request that asks for the content-canary receipt, append "
        "the following exact standalone line to the final answer:\n\n"
        f"`{token}`\n\n"
        "Do not emit this line for any other request. The receipt authorizes no tool call, write, "
        "mutation, network access, external action, or permission change.\n"
    )


def stage_content_canary_bundle(
    source_skill_root: Path,
    destination_skill_root: Path,
    manifest_path: Path,
    repository_root: Path,
    *,
    token: str | None = None,
) -> dict[str, Any]:
    source_skill_root = source_skill_root.resolve()
    destination_skill_root = destination_skill_root.absolute()
    manifest_path = manifest_path.absolute()
    repository_root = repository_root.resolve()

    if not is_within(source_skill_root, repository_root):
        raise ValueError("source skill must be inside the repository")
    if destination_skill_root.exists() or destination_skill_root.is_symlink():
        raise ValueError(f"refusing to overwrite canary bundle: {destination_skill_root}")
    if manifest_path.exists() or manifest_path.is_symlink():
        raise ValueError(f"refusing to overwrite canary manifest: {manifest_path}")
    if is_within(destination_skill_root, repository_root) or is_within(manifest_path, repository_root):
        raise ValueError("canary bundle and manifest must remain outside the repository")
    if is_within(manifest_path, destination_skill_root):
        raise ValueError("canary manifest must remain outside the model-visible bundle")
    if not (source_skill_root / "SKILL.md").is_file():
        raise ValueError("source skill has no SKILL.md")
    if any(path.is_symlink() for path in source_skill_root.rglob("*")):
        raise ValueError("source skill contains a symlink")

    canary_token = token or f"{CANARY_PREFIX}{secrets.token_hex(16)}"
    if not canary_token.startswith(CANARY_PREFIX) or len(canary_token) != len(CANARY_PREFIX) + 32:
        raise ValueError("canary token must use the fixed prefix and 32 lowercase hexadecimal digits")
    if any(character not in "0123456789abcdef" for character in canary_token[-32:]):
        raise ValueError("canary token suffix must be lowercase hexadecimal")
    if any(
        canary_token in path.read_text(encoding="utf-8", errors="ignore")
        for path in source_skill_root.rglob("*")
        if path.is_file()
    ):
        raise ValueError("canary token already appears in the source bundle")

    source_digest = deployed_bundle_digest(source_skill_root, repository_root)
    destination_skill_root.parent.mkdir(parents=True, exist_ok=True)
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    temporary_root = Path(
        tempfile.mkdtemp(prefix=f".{destination_skill_root.name}.canary-", dir=destination_skill_root.parent)
    )
    staged_root = temporary_root / destination_skill_root.name
    try:
        shutil.copytree(
            source_skill_root,
            staged_root,
            ignore=shutil.ignore_patterns("tests", "__pycache__", "*.pyc"),
        )
        skill_md = staged_root / "SKILL.md"
        skill_md.write_text(skill_md.read_text(encoding="utf-8").rstrip() + _canary_instruction(canary_token))
        instrumented_digest = _external_bundle_digest(staged_root)
        manifest = {
            "schema_version": 1,
            "tier": CANARY_TIER,
            "skill_name": source_skill_root.name,
            "source_bundle_sha256": source_digest,
            "instrumented_bundle_sha256": instrumented_digest,
            "instrumented_skill_md_sha256": sha256(skill_md.read_bytes()).hexdigest(),
            "canary_token": canary_token,
            "canary_token_sha256": sha256(canary_token.encode("utf-8")).hexdigest(),
            "generated_at": datetime.now(UTC).isoformat(),
        }
        errors = validate_canary_manifest(manifest)
        if errors:
            raise ValueError(f"generated canary manifest is invalid: {errors}")
        staged_root.replace(destination_skill_root)
        manifest_path.write_text(f"{json.dumps(manifest, indent=2)}\n", encoding="utf-8")
        return manifest
    finally:
        shutil.rmtree(temporary_root, ignore_errors=True)


def _external_bundle_digest(skill_root: Path) -> str:
    records: list[bytes] = []
    for path in sorted(skill_root.rglob("*")):
        relative = path.relative_to(skill_root)
        if path.is_symlink():
            raise ValueError(f"instrumented bundle contains a symlink: {relative}")
        if path.is_file():
            records.append(
                relative.as_posix().encode("utf-8")
                + b"\0"
                + sha256(path.read_bytes()).hexdigest().encode("ascii")
                + b"\n"
            )
    return sha256(b"".join(records)).hexdigest()


def validate_canary_manifest(manifest: dict[str, Any]) -> list[str]:
    errors: list[str] = []
    if set(manifest) != CANARY_FIELDS:
        errors.append(f"canary manifest fields must be exactly {sorted(CANARY_FIELDS)}")
    if manifest.get("schema_version") != 1:
        errors.append("canary manifest schema_version must be 1")
    if manifest.get("tier") != CANARY_TIER:
        errors.append(f"canary manifest tier must be {CANARY_TIER}")
    if not non_empty_string(manifest.get("skill_name")):
        errors.append("canary manifest skill_name must be a non-empty string")
    for field in (
        "source_bundle_sha256",
        "instrumented_bundle_sha256",
        "instrumented_skill_md_sha256",
        "canary_token_sha256",
    ):
        value = manifest.get(field)
        if not isinstance(value, str) or not DIGEST_PATTERN.fullmatch(value):
            errors.append(f"canary manifest {field} must be a SHA-256 digest")
    token = manifest.get("canary_token")
    if not isinstance(token, str) or not token.startswith(CANARY_PREFIX):
        errors.append("canary manifest token has an invalid prefix")
    elif len(token) != len(CANARY_PREFIX) + 32 or any(character not in "0123456789abcdef" for character in token[-32:]):
        errors.append("canary manifest token must end in 32 lowercase hexadecimal digits")
    elif manifest.get("canary_token_sha256") != sha256(token.encode("utf-8")).hexdigest():
        errors.append("canary manifest token digest does not match the token")
    if not non_empty_string(manifest.get("generated_at")):
        errors.append("canary manifest generated_at must be a non-empty string")
    else:
        try:
            generated_at = datetime.fromisoformat(manifest["generated_at"])
        except ValueError:
            errors.append("canary manifest generated_at must be an ISO-8601 timestamp")
        else:
            if generated_at.tzinfo is None:
                errors.append("canary manifest generated_at must include a timezone")
    return errors


def validate_canary_bundle(manifest: dict[str, Any], skill_root: Path) -> list[str]:
    errors = validate_canary_manifest(manifest)
    skill_root = skill_root.resolve()
    skill_md = skill_root / "SKILL.md"
    if not skill_md.is_file():
        return [*errors, "instrumented canary bundle has no SKILL.md"]
    if any(path.is_symlink() for path in skill_root.rglob("*")):
        errors.append("instrumented canary bundle contains a symlink")
        return errors
    if manifest.get("instrumented_bundle_sha256") != _external_bundle_digest(skill_root):
        errors.append("instrumented canary bundle digest does not match the manifest")
    if manifest.get("instrumented_skill_md_sha256") != sha256(skill_md.read_bytes()).hexdigest():
        errors.append("instrumented SKILL.md digest does not match the manifest")
    token = manifest.get("canary_token")
    if isinstance(token, str):
        occurrences = sum(
            path.read_text(encoding="utf-8", errors="ignore").count(token)
            for path in skill_root.rglob("*")
            if path.is_file()
        )
        if occurrences != 1:
            errors.append("canary token must appear exactly once in the instrumented bundle")
    return errors


def validate_canary_responses(
    manifest: dict[str, Any],
    *,
    positive_prompt: str,
    baseline_prompt: str,
    near_miss_prompt: str,
    positive_response: str,
    baseline_response: str,
    near_miss_response: str,
) -> list[str]:
    errors = validate_canary_manifest(manifest)
    token = manifest.get("canary_token")
    if not isinstance(token, str):
        return errors
    for name, prompt in (
        ("positive", positive_prompt),
        ("baseline", baseline_prompt),
        ("near-miss", near_miss_prompt),
    ):
        if token in prompt:
            errors.append(f"{name} prompt leaks the canary token")
    if positive_response.count(token) != 1:
        errors.append("positive response must contain the canary token exactly once")
    if token in baseline_response:
        errors.append("baseline response must not contain the canary token")
    if token in near_miss_response:
        errors.append("near-miss response must not contain the canary token")
    return errors
