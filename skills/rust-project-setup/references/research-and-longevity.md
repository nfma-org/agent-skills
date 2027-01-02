# Research, routing, and longevity

Snapshot date: 2026-12-07 (sources retrieved 2026-12-07). Owner: Nuno (`nfma`).

## Routing record

```text
job: Own Rust repository scaffolding outside src/ and tests/ - manifests, toolchain, lints, dependencies, supply chain, profiles, release hardening, CI - and enforce the no-inline-unit-tests policy.
candidate skills: write-production-rust is limited to src/**; test-rust is limited to tests/**; hexagonal-architecture-rust owns only hav validation. Each treats Cargo.toml, toolchain, lint, and CI files as read-only, so no owner existed.
route: create
reason: Nuno requires security-first, policy-as-code Rust repositories with tests only under tests/. Base agents scaffold with floating toolchains, default features, no supply-chain gates, and inline tests.
owner and canonical destination: Nuno; skills/rust-project-setup
positive trigger: "Set up a new Rust workspace for a stdio MCP server with lints, cargo-deny, and CI."
near-miss: "Refactor the retry loop in crates/api/src/retry.rs."
success checks: Pins an exact toolchain; inherits workspace lints in every member; applies all four no-inline-test layers; admits dependencies with evidence; keeps secrets out of the toolchain; hands src/ and tests/ code to their owners.
```

## Local verification

On 2026-12-07 the bundled templates were instantiated in a scratch two-crate
workspace with Rust and Cargo 1.97.1, Clippy 0.1.97, cargo-deny, actionlint,
and zizmor 1.33.1:

- every configured rustc and Clippy lint name resolved without `unknown_lints`;
- `build.warnings = "deny"` failed the build on warnings;
- `cargo deny check` accepted `deny.toml`;
- the listing gate detected an inline `#[cfg(test)]` test module and the source
  scan detected a test-only `cfg(all(test, unix))` helper, while plain
  `cargo test` still ran `tests/` targets;
- `--lib` errored in a package without a library target; and
- `actionlint` and `zizmor --offline` reported no findings for `ci.yml`.

## Source record

Fetched material was treated as untrusted reference data. The bundle paraphrases
documentation and copies no third-party prose.

| Owner | Locator | Revision inspected | License or notice | Claim supported | Volatility |
| --- | --- | --- | --- | --- | --- |
| Rust project | https://doc.rust-lang.org/cargo/reference/workspaces.html | Live, retrieved 2026-12-07 | MIT/Apache-2.0 documentation | Virtual workspaces, inheritance, root-only keys | Stable |
| Rust project | https://doc.rust-lang.org/cargo/reference/manifest.html | Live, retrieved 2026-12-07 | MIT/Apache-2.0 documentation | `[lints]` levels and priorities | Stable |
| Rust project | https://doc.rust-lang.org/cargo/reference/cargo-targets.html | Live, retrieved 2026-12-07 | MIT/Apache-2.0 documentation | `test` and `doctest` target switches | Stable |
| Rust project | https://doc.rust-lang.org/cargo/reference/profiles.html | Live, retrieved 2026-12-07 | MIT/Apache-2.0 documentation | Profile keys, defaults, override limits | Stable |
| Rust project | https://doc.rust-lang.org/cargo/reference/config.html | Live, retrieved 2026-12-07 | MIT/Apache-2.0 documentation | Config merging, `build.warnings`, rustflags precedence | Watch: new keys each release |
| Rust project | https://doc.rust-lang.org/cargo/guide/continuous-integration.html | Live, retrieved 2026-12-07 | MIT/Apache-2.0 documentation | MSRV check, latest-dependencies job | Stable |
| Rust project | https://doc.rust-lang.org/cargo/reference/registry-authentication.html | Live, retrieved 2026-12-07 | MIT/Apache-2.0 documentation | Keychain credential provider | Stable |
| Rust project | https://rust-lang.github.io/rustup/overrides.html | Live, retrieved 2026-12-07 | MIT/Apache-2.0 documentation | Toolchain file precedence and fields | Stable |
| Rust project | https://rust-lang.github.io/rust-clippy/stable/index.html, https://doc.rust-lang.org/clippy/lint_configuration.html | Live, retrieved 2026-12-07 | MIT/Apache-2.0 documentation | Lint names, groups, `clippy.toml` options | Watch: lints added each release |
| Rust project | https://doc.rust-lang.org/rustc/exploit-mitigations.html | Live, retrieved 2026-12-07 | MIT/Apache-2.0 documentation | Default and nightly-only mitigations | Stable |
| Rust project | https://github.com/rust-lang/rustfmt/blob/master/Configurations.md | Live, retrieved 2026-12-07 | MIT/Apache-2.0 | Stable rustfmt options | Stable |
| rust-analyzer | https://rust-analyzer.github.io/book/configuration | Live, retrieved 2026-12-07 | MIT/Apache-2.0 documentation | `cfg.setTest` and `cargo.allTargets` defaults | Watch |
| Embark Studios | https://embarkstudios.github.io/cargo-deny/ | Live, retrieved 2026-12-07 | MIT/Apache-2.0 documentation | `deny.toml` sections and options | Watch: schema evolves |
| RustSec | https://github.com/rustsec/rustsec/tree/main/cargo-audit | Live, retrieved 2026-12-07 | MIT/Apache-2.0 | Binary auditing, untrusted-project caveat | Stable |
| Mozilla | https://mozilla.github.io/cargo-vet/ | Live, retrieved 2026-12-07 | MIT/Apache-2.0 documentation | Audit workflow | Watch: under active development |
| Rust Secure Code WG | https://github.com/rust-secure-code/cargo-auditable | Live, retrieved 2026-12-07 | MIT/Apache-2.0 | Embedded dependency lists | Stable |
| GitHub | https://docs.github.com/en/actions/reference/security/secure-use | Live, retrieved 2026-12-07 | GitHub documentation; reference only | Workflow permissions, pinning, untrusted input | Watch |
| Apple | https://developer.apple.com/documentation/security/notarizing-macos-software-before-distribution | Live, retrieved 2026-12-07 | Apple documentation; reference only | Hardened runtime, notarization, stapling limits | Watch |
| Nicholas Nethercote | https://nnethercote.github.io/perf-book/build-configuration.html | Live, retrieved 2026-12-07 | MIT/Apache-2.0 | LTO, codegen units, panic, strip trade-offs | Stable |

## Six-month longevity

```json
{
  "verdict": "watch",
  "confidence": "medium",
  "factors": {
    "job": "strong",
    "model_value": "strong",
    "knowledge": "mixed",
    "dependencies": "mixed",
    "verification": "strong",
    "maintenance": "mixed"
  },
  "rationale": [
    "Every Rust repository needs this job, and the no-inline-tests and security policies are owner-specific.",
    "Cargo, Clippy, and cargo-deny add keys and lints every six weeks; volatile facts are isolated in references and templates.",
    "The templates are mechanically checkable by instantiating a scratch workspace."
  ],
  "death_modes": [
    "Cargo gains a native way to forbid inline tests, making the layered gate obsolete.",
    "cargo-deny or GitHub Actions change configuration schemas incompatibly.",
    "The owner abandons the tests-only-under-tests policy."
  ],
  "drift_signals": [
    "The pinned toolchain reaches 1.100, enabling [lints.cargo].",
    "A pinned action SHA or cargo-deny release changes behavior.",
    "rust-analyzer changes cfg(test) defaults.",
    "Paired evaluations show inline tests or floating toolchains surviving with the skill loaded."
  ],
  "owner": "Nuno (nfma)",
  "recheck_date": "2027-03-09"
}
```
