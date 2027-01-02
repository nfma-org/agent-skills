# hexagonal-architecture execution evals (Rust)

Paired, agent-in-the-loop trials that measure whether `hexagonal-architecture`
and `hexagonal-architecture-rust` change the Rust workspace an agent actually
builds, graded deterministically.

## Design

- One greenfield fixture, `fixtures/ratebook-greenfield`: a command-line tool
  that calls a vendor HTTP API with retries, reads its key from the macOS
  keychain and its settings from a TOML file, and enforces a business rule.
- Each trial runs Claude Code with `Read`, `Glob`, `Grep`, `Skill`, `Edit`, and
  `Write`; no shell, network tools, MCP servers, or subagents. The treatment arm
  carries both skills under `.claude/skills/`; the baseline arm carries none.
- A macOS `sandbox-exec` profile confines writes to the trial workspace and
  denies reads of this repository, the main `agent-skills` checkout,
  `~/.agents`, `~/.claude/skills`, earlier smoke answers, and sibling trials.
- `suite.json` pre-registers the criteria, critical flags, trials per arm, and
  thresholds before any run.

## Graders

Cargo grading requires macOS `sandbox-exec`, a local Rust toolchain and cached
dependencies. Builds and tests run offline with a private home and loopback-only
networking, including calibration and regrading.

`scripts/hexagonal_rust_evals.py` reads the resulting Cargo workspace:

- `layout-names`: crates are named per the Rust bridge layout;
- `layers-present`, `dependency-direction`, `core-free-of-technology`,
  `retries-in-outbound-adapter`, `effects-only-in-adapters`,
  `contracts-are-traits`, `adapter-dtos-and-conversions`: the structural rules,
  with crate roles also recognized under common alternative names so these
  criteria grade structure rather than naming;
- non-critical: the workspace builds, its tests pass, tests exist per layer, no
  inline tests, the keychain read sits in an outbound adapter, the
  supported-currency rule sits in a service, and the skills were loaded.

The DTO check looks for `From`/`TryFrom` from a local type to a domain
type, or a method on a local type taking explicit context and returning a
domain type directly or in `Result`. It checks signatures, not the method's
semantics. The reference tests exercise request matching and domain validation.

Test support (`-fakes`, `-test-doubles`, `-stand-in`, `-test-support` or
`-testing`) must be an unpublished library consumed by dev dependencies only.
A normal or build dependency, including a target-specific or renamed one,
invalidates that exemption. Stand-ins never count toward production adapters.

For new trials, both arms get at most one compilation repair. A successful
agent whose workspace fails to compile receives up to 16 KiB of compiler
diagnostics, not scores or hints. Each trial reserves 20% of its time and
dollar limits for repair, independent of the first pass's cost. The example
below allows $12 and 60 minutes for generation, $3 and 15 minutes for repair
($90 nominal maximum for six trials). No repair runs on missing cost, a
generation overrun or a test-only failure. A failed or interrupted repair
leaves the first submission and verdict intact. Reports separate first and
final build rates. Both traces are retained, and skill discovery is measured
on the original turn. Each build uses a disposable copy.
`regrade` never invokes a model or repairs saved code. It writes
`regraded-report.json` alongside the original report.

Missing, duplicate or interrupted trials invalidate the arm. Partial work
can diagnose a grader problem but cannot establish a pass or score lift.

## Calibration

`calibrate` grades three solutions and eight single-flaw mutations:

- the untouched fixture fails every critical criterion;
- `reference/ratebook` passes every criterion, including building and testing;
- `counterexample/ratebook`, shaped like a rejected design, fails each
  structural criterion;
- each mutation of the reference fails the criterion it targets.

## Commands

```console
python scripts/hexagonal_rust_evals.py calibrate
python scripts/hexagonal_rust_evals.py run --max-budget-usd 15.00 --output-parent ~/.local/share/hex-evals/<run>
python scripts/hexagonal_rust_evals.py regrade --evidence-root ~/.local/share/hex-evals/<run>
```
