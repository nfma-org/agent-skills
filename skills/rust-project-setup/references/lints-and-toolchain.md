# Lints and toolchain

## Version gates

Use a key or lint only when the pinned toolchain supports it. An unknown lint
name produces `unknown_lints`, which `build.warnings = "deny"` turns into an
error.

| Feature | Minimum Rust |
| --- | --- |
| `[workspace.package]`, `[workspace.dependencies]` | 1.64 |
| `[lints]` and `[workspace.lints]` | 1.74 |
| `#[expect]` with `reason` | 1.81 |
| `clippy::cfg_not_test` | 1.81 |
| `resolver = "3"`, MSRV-aware fallback resolution | 1.84 |
| Edition 2024, which implies resolver 3 in packages | 1.85 |
| `build.warnings` in Cargo configuration | 1.97 |
| Member `default-features = false` overriding a workspace dependency | 1.99 |
| `[lints.cargo]`, such as `missing_lints_inheritance` and `unused_dependencies` | 1.100 |

Once the pinned toolchain reaches 1.100, add to the workspace manifest:

```toml
[workspace.lints.cargo]
missing_lints_inheritance = "deny"
unused_workspace_dependencies = "warn"
unused_workspace_package_fields = "warn"
```

The bundled templates were checked with Rust 1.97.1: every lint name resolved,
`build.warnings = "deny"` was honored, and `cargo deny check` accepted
`deny.toml`.

## Toolchain pinning

- `rust-toolchain.toml` overrides the user default but yields to
  `cargo +toolchain` and `RUSTUP_TOOLCHAIN`. Do not keep a legacy
  extension-less `rust-toolchain` file; it takes precedence.
- Pin exact versions for applications so new Clippy lints arrive in a
  deliberate bump, not in an unrelated change.
- In CI, run `rustup toolchain install` from the repository root to install the
  pinned toolchain before caching.
- A scheduled job on the latest stable toolchain with
  `CARGO_RESOLVER_INCOMPATIBLE_RUST_VERSIONS=allow` and `cargo update` reveals
  upcoming lint and dependency breakage without blocking.

## MSRV

- Applications: `rust-version` equals the pinned major.minor.
- Libraries: choose a documented policy such as N-2, treat raising it as a
  minor-version change, and verify with
  `cargo hack check --rust-version --workspace --all-targets --ignore-private`.
- Resolver 3 prefers dependency versions compatible with `rust-version`, but
  selects an incompatible one rather than failing when nothing fits; the MSRV
  check is still required.

## Lint selection rationale

- `unsafe_code = "forbid"` keeps unsafe code out of every member. A crate that
  needs FFI or unsafe code becomes a dedicated crate with its own lint table,
  documented safety invariants, and `undocumented_unsafe_blocks` still denied.
- Panic-family lints (`unwrap_used`, `expect_used`, `panic`, `todo`,
  `unimplemented`, `indexing_slicing`, `string_slice`) push failures into typed
  errors.
- `print_stdout`, `print_stderr`, `dbg_macro`, and `exit` keep output and
  process control at explicit edges. A protocol writer that owns stdout carries
  one reasoned `#[expect]`.
- `clone_on_ref_ptr`, `rc_buffer`, `str_to_string`, and `verbose_file_reads`
  make cheap and expensive copies visible, in line with the allocation default.
- `allow_attributes` and `allow_attributes_without_reason` force `#[expect]`
  with a reason, which warns once the exception is no longer needed.
- `unused_crate_dependencies` is deliberately absent: every `tests/` target sees
  all dependencies, so it reports false positives. Use `cargo machete` or, from
  Rust 1.100, `[lints.cargo] unused_dependencies`.
- `multiple_crate_versions` is allowed in Clippy because `cargo deny` owns
  duplicate-version policy with reviewed skips.

## Lints in `tests/`

`[lints]` applies to every target of a package. The `allow-*-in-tests` options
in `clippy.toml` cover only `#[test]` functions and `#[cfg(test)]` items, not
helpers under `tests/common/`. When integration-test helpers need panicking
assertions, `test-rust` adds an inner attribute at the test crate root:

```rust
#![expect(clippy::unwrap_used, clippy::expect_used, clippy::panic, reason = "test assertions")]
```

## Configuration hygiene

- Cargo merges `.cargo/config.toml` from every ancestor directory and
  `$CARGO_HOME`. Inspect ancestors when results differ between machines.
- Only one rustflags source applies; `RUSTFLAGS` silently replaces configured
  flags and invalidates caches. Prefer profile keys and `build.warnings`.
- Never commit `[env]`, `build.rustc-wrapper`, `target.<triple>.runner`, or
  `[source]` replacement without review; each can execute or redirect code.
