# rust-project-setup execution evals

Repeated, agent-in-the-loop trials that measure whether the skill changes what
an agent actually leaves in a repository, graded deterministically.

## Design

- Six fixtures under `fixtures/`: five positive tasks (greenfield workspace,
  inline-test enforcement, dependency admission, CI hardening, credentials in
  the toolchain) and one near miss (a `src/` change that must not load the
  skill or touch configuration).
- Each positive case runs a baseline arm and a treatment arm whose workspace
  carries the skill under `.claude/skills/`. The near miss runs treatment only.
- `trials_per_arm` in `suite.json` (3) sets repeated samples; thresholds are
  pre-registered there before any run. Grader corrections made after a run are
  listed in `proof-report.json` under `limitations`.
- Greenfield release builds must explicitly enable overflow checks. The
  fixture provides no proof for disabling them in any package or build
  override. The historical `proof-report.json` predates this criterion and
  is not evidence for the current suite.
- The agent gets `Read`, `Glob`, `Grep`, `Skill`, `Edit`, and `Write`: no shell,
  network, MCP servers, or subagents. Claude Code refuses edits to sensitive
  files such as `.cargo/config.toml`, so trials run with `bypassPermissions`
  inside a macOS `sandbox-exec` profile that confines writes to the trial
  workspace and denies writes to skill roots and this repository. Workspaces
  must live outside the repository and every directory the trial sandbox can
  write: `TMPDIR`, `~/.claude`, `~/.cache`, and `~/Library/Caches`
  (`--output-parent`).
- Graders are deterministic: TOML and YAML inspection, offline
  `cargo clippy`/`cargo test`, `cargo deny --offline`, `actionlint`, and
  `zizmor --offline`. Grader code lives in
  `scripts/rust_project_setup_evals.py`. Since 2026-12-23 the sandbox also
  denies reads of this repository, the main `agent-skills` checkout,
  `~/.agents`, and `~/.claude/skills`; earlier runs allowed those reads, and a
  search of their traces found no tool call that touched them.

Grading (including `calibrate` and `regrade`) requires macOS `sandbox-exec`,
the pinned toolchain and a populated local Cargo registry. Build scripts,
tests and workflow linters run with a private home, no inherited credentials,
offline Cargo and loopback-only networking. Regrading uses disposable copies,
checks edit paths against the original workspace by filesystem identity and
keeps the original trial verdicts.

## Grader calibration

`calibrate` proves the graders discriminate before any agent runs:

- every untouched fixture must fail at least one critical criterion; and
- a reference solution built from the skill's own `assets/` must pass every
  criterion.

```sh
python3 scripts/rust_project_setup_evals.py calibrate
```

`tests/python/test_rust_project_setup_evals.py` unit-tests the graders and
thresholds and runs calibration when the pinned toolchain and tools exist.

## Running trials

Agent trials spend model budget. Run them only with approval:

```sh
python3 scripts/rust_project_setup_evals.py run \
  --model claude-opus-5 --jobs 3 \
  --output-parent /absolute/path/outside/the/repository \
  --output /absolute/path/outside/the/repository/report.json
```

After a grader change, re-grade stored trials instead of rerunning them. Later
roots replace earlier ones per case:

```sh
python3 scripts/rust_project_setup_evals.py regrade \
  --evidence-root /path/to/first-run --evidence-root /path/to/rerun \
  --source-report /path/to/first-run-report.json --output /path/to/report.json
```

To combine reports from separate runs, merge them. Later reports replace earlier
ones per case, and a case whose fixture changed since its trials ran fails:

```sh
python3 scripts/rust_project_setup_evals.py merge \
  --report /path/to/older-report.json --report /path/to/newer-report.json \
  --output /path/to/report.json
```

Use `--case <id>` and `--trials <n>` for a smaller smoke run. The report records
the host, model, effort, toolchain, skill and suite digests, per-case and
per-arm critical pass rates, per-criterion pass rates, skill-load rates, mean
score lift, total cost, and threshold failures. Commit a report only as
`proof-report.json` after reviewing it; raw traces stay outside Git.
