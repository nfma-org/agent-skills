# No inline unit tests

Policy: production targets under `src/` contain no test code. Every test lives
under a package's `tests/` directory and exercises the public API or a binary.

## What counts as inline test code

- `#[test]`, `#[bench]`, or any test-framework attribute in `src/**`;
- a `#[cfg(test)]` module, function, constant, or import;
- any `cfg(...)` or `cfg_attr(...)` predicate that mentions `test`, such as
  `cfg(any(test, feature = "x"))` or `cfg(not(test))`;
- a Cargo feature that exists only so tests can reach internals; and
- executable doctests.

In-memory fakes for services and outbound ports are adapters, not tests. Put them in a
`publish = false` crate under `crates/`, such as `crates/<capability>-fakes`,
and depend on it from `tests/` through `[dev-dependencies]`.

## Verified Cargo behavior

Observed with Rust and Cargo 1.97.1 in a scratch workspace whose library had
`test = false` and `doctest = false`:

| Command                        | Builds `src` with `cfg(test)`? | Result                                                           |
| ------------------------------ | ------------------------------ | ---------------------------------------------------------------- |
| `cargo test`                   | No                             | Runs only `tests/` targets                                       |
| `cargo test --tests`           | No                             | Runs only `tests/` targets                                       |
| `cargo test --lib` or `--bins` | Yes                            | Runs inline tests; explicit target flags override `test = false` |
| `cargo test --all-targets`     | Yes                            | Same as above                                                    |
| `cargo clippy --all-targets`   | Yes                            | Lints `cfg(test)` code                                           |
| `cargo test --doc`             | No                             | Runs nothing when `doctest = false`                              |

Consequences:

- `test = false` removes the unit-test harness from ordinary runs but rejects
  nothing. Inline tests would silently stop running.
- Listing tests with explicit `--lib --bins` compiles `cfg(test)` code, so the
  listing gate catches both hand-written and macro-generated tests.
- `#[cfg(test)]` helpers without a `#[test]` are invisible to the listing; only
  the source scan catches them.

## Enforcement layers

1. Manifest: `[lib] test = false` and `doctest = false`; `test = false` on every
   explicit `[[bin]]` table. Declare binaries explicitly so the switch applies.
2. Lint: `clippy::cfg_not_test = "deny"` rejects `cfg(not(test))` (Clippy 1.81+).
   No rustc or Clippy lint rejects a positive `cfg(test)`, and
   `clippy::tests_outside_test_module` pushes in the opposite direction; leave it
   disabled.
3. Listing gate, in CI and before reporting:

   ```sh
   listed="$(cargo test --workspace --lib --bins --all-features --locked -- --list --format terse)"
   if grep -E ': (test|bench)$' <<<"$listed"; then exit 1; fi
   ```

   Do not add `-q`; keep the libtest listing intact for the match.
   `--lib` fails in a workspace with no library target; use `--bins` alone there.

4. Source scan:

   ```sh
   if grep -rnE '#[[:space:]]*!?\[[[:space:]]*cfg(_attr)?[[:space:]]*\(.*\btest\b' --include='*.rs' crates/*/src; then exit 1; fi
   ```

   Adjust the path for a single-package layout (`src`). The scan is
   line-oriented; a predicate split across lines needs a syntax-aware checker
   such as the one bundled with `write-production-rust`.

## Rejected mechanism

A `#[cfg(test)] compile_error!(...)` guard in each crate root does fail
`cargo test --lib` and `cargo clippy --all-targets`. Do not use it:
rust-analyzer sets `cfg(test)` for local crates and passes `--all-targets` by
default (`rust-analyzer.cfg.setTest`, `rust-analyzer.cargo.allTargets`), so every
editor shows a permanent error unless each developer reconfigures it.

## Doctests

Doctests are executable tests inside `src/`, so the policy disables them and
verifies documentation examples from `tests/` instead:

- Each Rust example is a real file, `tests/doc_examples/<name>.rs`. Cargo only
  discovers `tests/*.rs` and `tests/<dir>/main.rs`, so `tests/doc_examples/main.rs`
  is the single test target and declares every example with `mod <name>;`.
  `tests/docs.rs` fails when an example file is not declared there, and when a
  fenced example in `README.md` or `docs/*.md` differs from its file. One
  source, so nothing drifts or silently stops running.
- Examples in other forms, such as CLI invocations or protocol messages, are
  extracted by `tests/docs.rs` and executed against the built artifact, with the
  documented output asserted.
- Rustdoc comments in `src/` describe behaviour in prose and link to the
  documentation; they carry no code blocks that would need compiling.
