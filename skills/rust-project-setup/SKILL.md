---
name: rust-project-setup
description: Create, configure, audit, or update the scaffolding of a Rust repository outside source and test code - Cargo workspace and package manifests, rust-toolchain.toml and MSRV, lint and formatting configuration, .cargo/config.toml, dependency admission and feature policy, cargo-deny and other supply-chain controls, build and release profiles, binary hardening and signing, and CI workflows. Use when starting a Rust project, adding or upgrading a dependency, changing lints, profiles, or toolchains, enforcing the no-inline-unit-tests policy, or preparing a Rust release. Do not use for Rust code under src/ (use write-production-rust) or tests under tests/ (use test-rust).
---

# Rust Project Setup

Own everything around Rust code: manifests, toolchain, lints, dependencies,
profiles, release, and CI. Turn every policy into a machine check that fails
closed. Pair with `write-production-rust` for `src/**` and `test-rust` for
`tests/**`; apply `hexagonal-architecture` when choosing crate boundaries.

## 1. Gate the scope

This skill owns:

- every `Cargo.toml`, `Cargo.lock` changes made through Cargo, and
  `rust-toolchain.toml`;
- `.cargo/config.toml`, `clippy.toml`, `rustfmt.toml`, `deny.toml`, and
  `supply-chain/`;
- `.github/workflows/**` and release, signing, and provenance configuration;
- whether a build script may exist. Author any approved `build.rs` with the
  production rules of `write-production-rust`.

It does not edit `src/**`, `tests/**`, `examples/**`, or `benches/**` code. In a
mixed request, finish the scaffolding portion and hand code changes to the
owning skill explicitly.

In an existing repository, preserve conventions that satisfy these rules and
change only what the request covers. Ask for approval before installing tools,
publishing crates, signing with a real identity, changing branch protection, or
adding network access to builds.

## 2. Inventory before changing

Record, read-only:

- workspace shape, members, editions, `rust-version`, and resolver;
- the toolchain file and installed toolchains (`rustup toolchain list`);
- lint tables, `clippy.toml`, `rustfmt.toml`, and `.cargo/config.toml`,
  including ancestor-directory configs that Cargo merges;
- the lockfile, `deny.toml`, and existing CI workflows; and
- which tools are installed: `cargo-deny`, `cargo-audit`, `cargo-hack`,
  `cargo-machete`, `cargo-vet`, `cargo-auditable`, `actionlint`, `zizmor`.

Never install a missing tool without approval. Report it as a prerequisite.

## 3. Choose the layout

- For a durable application with external devices, use a virtual workspace
  with `members = ["crates/*"]`. Put domain, application behavior, and port
  traits in a core crate with no I/O dependencies. Give an adapter family its
  own crate when it pulls heavy or risky dependencies. Make the binary crate the
  edge assembly. The compiler then enforces inward dependencies.
- For a small single-purpose tool, use one package with purpose-named modules,
  and validate direction with `hexagonal-architecture-rust` when a structural
  claim is made.
- Do not add crates that no responsibility justifies. Name crates by capability.
- Keep `resolver`, `[profile.*]`, and `[patch]` in the root manifest only; Cargo
  ignores them in members.

Start from [the workspace manifest](assets/workspace-Cargo.toml) and [the member
manifest](assets/member-Cargo.toml).

## 4. Pin the toolchain and MSRV

Read [lints and toolchain](references/lints-and-toolchain.md) before changing a
toolchain, MSRV, edition, or lint table.

- Pin an exact stable release in [`rust-toolchain.toml`](assets/rust-toolchain.toml)
  with the minimal profile plus `clippy`, `rustfmt`, and `rust-src`. Bump it in
  its own change.
- Set `rust-version` to the pinned major.minor for applications. For published
  libraries, adopt an explicit policy such as N-2 and check it in CI.
- Use edition 2024 and write `resolver = "3"` explicitly in virtual manifests.
- Commit `Cargo.lock` for every package and run every CI Cargo command with
  `--locked`.
- Use only configuration keys and lint names the pinned toolchain supports.

## 5. Configure lints and formatting

- Copy the workspace lint tables from the template. Every member declares
  `[lints] workspace = true`; omitting it silently drops all lints, and it
  cannot be combined with local lint keys.
- Give lint groups `priority = -1`. Never enable the whole Clippy `restriction`
  group; select individual lints.
- Allow exceptions only with `#[expect(lint, reason = "...")]` on the narrowest
  item. The template denies `allow_attributes`, so stale exceptions surface.
- Use [`clippy.toml`](assets/clippy.toml) to forbid environment and
  argument reads outside the configuration module and blocking sleeps. The
  configuration module carries the one reasoned `#[expect]`.
- Deny warnings through [`.cargo/config.toml`](assets/cargo-config.toml)
  `build.warnings = "deny"`, not `RUSTFLAGS`.
- Use only stable [`rustfmt`](assets/rustfmt.toml) options.

## 6. Forbid inline unit tests

Tests live only under `tests/`. `src/**` contains no `#[test]`, no
`#[cfg(test)]` module or helper, no `cfg(test)` branch, and no test-only feature.
Doctests are disabled; documentation examples are verified from `tests/`
instead, so they cannot drift.

Read [the no-inline-tests contract](references/no-inline-tests.md) before
setting up or auditing enforcement. Apply every layer:

1. `test = false` on `[lib]` and on every explicit `[[bin]]`, plus
   `doctest = false` on `[lib]`;
2. `clippy::cfg_not_test = "deny"`;
3. a CI step that lists unit tests with
   `cargo test --workspace --lib --bins -- --list --format terse` and fails if
   any exist; and
4. a CI scan that fails on any `cfg(test)` attribute under `crates/*/src`.

`test = false` alone only hides inline tests. Do not add a
`#[cfg(test)] compile_error!` guard; rust-analyzer enables `cfg(test)` by
default, so the guard becomes a permanent editor error.

## 7. Admit dependencies deliberately

Read [dependencies and supply chain](references/dependencies-and-supply-chain.md)
before adding, upgrading, or removing a dependency.

- Prefer `std` and crates already in the graph. Record admission evidence for
  every new crate: purpose, maintenance, license, `rust-version`, added
  transitive crates, build scripts or proc macros, and unsafe footprint.
- Declare external crates once in `[workspace.dependencies]` with
  `default-features = false`, and enable features at each member. Keep features
  additive, use `dep:` for optional dependencies, and never use wildcard
  versions. Use git dependencies only with approval, pinned by `rev`.
- Prefer pure-Rust crates and `rustls` over native TLS or C bindings.
- Start from [`deny.toml`](assets/deny.toml). Every advisory ignore
  or ban skip carries a reason, and advisory ignores carry an expiry.
- List every dependency allowed a build script in
  `bans.build.allow-build-scripts`.

## 8. Set profiles and release hardening

Read [release and hardening](references/release-and-hardening.md) before
changing profiles or preparing a shipped artifact.

- Release keeps `overflow-checks = true`, thin LTO, one codegen unit, line
  tables, packed split debug info that is archived but not shipped, and
  stripped symbols.
- Never disable overflow checks workspace-wide. A package exception requires
  a checked proof covering every affected operation, enforced in CI. Without
  that evidence, keep checks on. See the release guide above.
- Use `panic = "unwind"` for long-running services so task panics surface as
  errors and destructors that wipe secrets run. Use `panic = "abort"` only for
  one-shot tools, and record why.
- Rely on the compiler's default hardening. Never use nightly-only mitigations
  for production.
- Re-sign and verify macOS binaries after any post-link modification. Use
  Developer ID signing with the hardened runtime and a secure timestamp for
  distribution.
- Build shipped binaries with `cargo auditable` and attest them in release CI.
- Hand runtime hardening, such as disabling core dumps, to
  `write-production-rust`.

## 9. Wire CI gates

Start from [the CI workflow](assets/ci.yml) and refresh every pinned
action SHA from its upstream release before use.

- Required gates: format check, Clippy on all targets with warnings denied, the
  inline-test gate, integration tests, rustdoc with warnings denied, and
  `cargo deny check`.
- Add `cargo hack check --rust-version` for libraries with an MSRV policy,
  `cargo semver-checks` for published libraries, and a scheduled latest
  dependencies job that may fail without blocking.
- Harden workflows: top-level `contents: read`, per-job permission widening,
  full-SHA action pins, `persist-credentials: false`, no untrusted code under
  `pull_request_target`, and event data passed through `env`. Lint workflows
  with `actionlint` and `zizmor` when installed.

## 10. Keep secrets out of the toolchain

- Never place secrets in manifests, `.cargo/config.toml` (including `[env]`),
  build scripts, `env!` or `option_env!`, `RUSTFLAGS`, or CI logs.
- Store registry tokens with the `cargo:macos-keychain` credential provider in
  user-level configuration, never `cargo:token`. Publish from CI with trusted
  publishing.
- Fetch runtime secrets in application code at startup, as
  `write-production-rust` describes; the build never sees them.

## 11. Verify and report

From the workspace root, run whatever is installed and applicable:

```sh
cargo fmt --all --check
cargo clippy --workspace --all-targets --all-features --locked
cargo test --workspace --lib --bins --all-features --locked -- --list --format terse
cargo test --workspace --all-features --locked
RUSTDOCFLAGS="-D warnings" cargo doc --workspace --no-deps --all-features --locked
cargo deny check
actionlint .github/workflows/*.yml
zizmor --offline .github/workflows/
```

Treat a listed unit test or a `cfg(test)` scan match as a failure.

Report:

- files created or changed and the policy each enforces;
- toolchain, MSRV, edition, and dependency decisions with admission evidence;
- gates run, their results, and missing tools as prerequisites;
- owner decisions taken, including panic strategy, doctest policy, and MSRV; and
- code changes handed to `write-production-rust` or `test-rust`.

Provenance and maintenance: [research and longevity](references/research-and-longevity.md).
