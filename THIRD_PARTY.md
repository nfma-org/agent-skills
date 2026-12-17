# Third-party skills

Third-party content retains its upstream license. The repository-level MIT license applies only where no different upstream license is identified.

## Hugging Face skills

The following directories are unmodified copies from `huggingface/skills`, plugin version `1.0.23`:

- `hf-cli`
- `hf-mem`
- `huggingface-best`
- `huggingface-community-evals`
- `huggingface-datasets`
- `huggingface-gradio`
- `huggingface-local-models`
- `huggingface-lora-space-builder`
- `huggingface-paper-publisher`
- `huggingface-papers`
- `huggingface-spaces`
- `huggingface-tool-builder`
- `huggingface-trackio`
- `huggingface-zerogpu`
- `train-sentence-transformers`
- `transformers-js`
- `trl-training`

Source: <https://github.com/huggingface/skills>

License: Apache-2.0; see `LICENSES/huggingface-skills-Apache-2.0.txt`.

## SkillGuard

`skills/skillguard` is an unmodified snapshot installed from `LLMSecurity/skillguard` on 2026-08-15. Its preserved `README.md` declares the MIT license.

Source: <https://github.com/LLMSecurity/skillguard>

## skill-audit

`skills/skill-audit` is a byte-verified port of the installable documentation
published with the immutable `nfma/skill-audit` release. The ignored runtime
executable is downloaded from that release and verified against the tracked,
attested descriptor before execution. The upstream package declares the MIT
license and records its own upstream history.

The [release](https://github.com/nfma-org/skill-audit/releases/tag/v0.10.2)
moved to `nfma-org/skill-audit` after signing. The descriptor and signing
certificate retain the original `nfma/skill-audit` identity. The
[Sigstore bundle](.github/attestations/skill-audit-v0.10.2.sigstore.json)
covers both the descriptor and executable. It was retrieved with
`gh attestation download .skill-audit-release.json --owner nfma --predicate-type https://slsa.dev/provenance/v1`.

Pinned release: `v0.10.2`

Release commit: `852f68e532799e89fd9fc48f9f86350873ab1bdd`
