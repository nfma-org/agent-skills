# Release and hardening

## Profiles

Profiles take effect only in the root manifest. Per-package overrides cannot
set `panic`, `lto`, or `rpath`.

| Key | Template value | Reason |
| --- | --- | --- |
| `overflow-checks` | `true` in release | Catch invariant failures. Use `checked_*` for recoverable overflow; saturation and wrapping require explicit domain semantics. |
| `lto` | `"thin"` | Most of fat LTO's benefit at lower link cost. `false` means thin-local, not off; use `"off"` to disable. |
| `codegen-units` | `1` | Better optimization for shipped binaries. |
| `debug` | `"line-tables-only"` | Useful backtraces at low size cost. |
| `split-debuginfo` | `"packed"` | On macOS, produces a `.dSYM` to archive for symbolication. |
| `strip` | `"symbols"` | Ships a stripped binary. |
| `panic` | `"unwind"` | See below. |
| `[profile.dev.package."*"] opt-level` | `1` | Faster dependencies in development without losing shared monomorphizations. |

Raising `opt-level` for one dependency has little effect on generic code, which
is compiled in the crate that instantiates it.

## Overflow exceptions

Keep `[profile.release] overflow-checks = true`. Prefer a validated range or a
wider intermediate over disabling checks. A proof about one expression does
not justify changing a package or workspace.

Only consider `[profile.release.package."<name>"] overflow-checks = false`
when a measurement justifies it and a machine-checked proof covers **all**
affected arithmetic for every supported input, target width and feature set.
Record the input bounds, where they are enforced in release, the proof command
and its scope. For bounded Rust code, Kani can check the actual operations
with overflow checks enabled. Reject assumptions that exclude valid inputs,
unproved loop bounds, and proofs of a different arithmetic model.

Run the proof in CI on every relevant change. If coverage is incomplete or
the proof stops passing, retain or restore checks. A benchmark, passing tests,
`debug_assert!` or a comment alone is not proof.

## Panic strategy

- `unwind`: a panicking Tokio task surfaces as a `JoinError` and the runtime
  survives; destructors run, so secrets in zeroize-on-drop wrappers are wiped.
  Use it for long-running services and servers.
- `abort`: smaller and faster, but the whole process dies on any panic and
  destructors do not run. Use it only for one-shot tools, and only when a
  supervisor restarts long-running processes. Tests, build scripts, and proc
  macros always unwind.
- `panic = "immediate-abort"` is unstable; do not use it.

## Platform hardening

- Linux targets get PIE, non-executable stacks, stack-clash protection, and full
  RELRO by default. Stack protectors and control-flow integrity are nightly-only;
  do not ship nightly builds for them.
- Every executable on Apple silicon must be signed. The linker applies an ad-hoc
  signature; `strip`, `install_name_tool`, or any post-link edit invalidates it.
  Re-sign and run `codesign -vvv --strict <binary>` in the release job.
- Distribution builds use a Developer ID Application certificate:

  ```sh
  codesign --force --options runtime --timestamp \
    --sign "Developer ID Application: <Team> (<TEAMID>)" <binary>
  ```

  Add no entitlements unless required, and never `get-task-allow`. Inspect with
  `codesign -dvv` and `codesign -d --entitlements :- <binary>`.
- Notarize with `xcrun notarytool submit <zip> --keychain-profile <profile>
  --wait` using credentials stored by `xcrun notarytool store-credentials`.
  Tickets cannot be stapled to a bare binary or zip; ship a `.pkg` or `.dmg` when
  offline verification matters.
- Disabling core dumps and similar process hardening is runtime code; hand it to
  `write-production-rust`.

## Provenance and reproducibility

- Build shipped binaries with `cargo auditable build --release --locked`, which
  embeds the dependency list for `cargo audit bin` and other scanners.
- Attest release artifacts with GitHub artifact attestations, granting
  `id-token: write` and `attestations: write` only to the release job.
  Consumers verify with `gh attestation verify <binary> -R <owner>/<repo>`.
- Remap local paths with `--remap-path-prefix` for the workspace and
  `$CARGO_HOME` in release builds when paths must not leak. Cargo's
  `trim-paths` is unstable; do not depend on it.
