# Dependencies and supply chain

## Admission checklist

Record for each new or upgraded direct dependency, in the change description:

1. Need: why `std` or a crate already in the graph (`cargo tree -i <crate>`)
   does not suffice.
2. Maintenance: latest release, number of owners, issue responsiveness, and
   RustSec history.
3. Compatibility: its `rust-version` is at or below the project's.
4. License: on the `deny.toml` allow-list, or an approved per-crate exception.
5. Cost: crates added, from `cargo tree -e normal -p <crate>` before and after.
6. Build-time code: build scripts and proc macros it brings. Build scripts must
   be listed in `bans.build.allow-build-scripts`.
7. Unsafe footprint: `cargo geiger` output when installed, read as audit input
   rather than a verdict.

Reject a dependency that only saves a few lines of straightforward code.

## Declaring dependencies

- Declare every external crate once in `[workspace.dependencies]` with
  `default-features = false`. Members write `name = { workspace = true,
  features = [...] }`. Features listed at the workspace level apply to every
  member and cannot be removed there.
- Feature unification can re-enable defaults through another path; inspect with
  `cargo tree -e features -i <crate>`.
- Keep project features additive. Avoid mutually exclusive features; split
  crates or select at runtime instead. Use `dep:name` for optional dependencies
  and `name?/feature` for weak enabling.
- Never write wildcard version requirements. Pin git dependencies with `rev`,
  and only with approval.
- Inspect duplicates with `cargo tree -d`. The same version listed twice means
  divergent feature sets; align them.
- Find unused dependencies with `cargo machete` as a gate, or periodically with
  `cargo +nightly udeps`, which needs nightly and therefore never gates.

## Lockfile

- Commit `Cargo.lock` for applications and libraries alike. A library's
  lockfile does not constrain its consumers, so libraries also need the
  scheduled latest-dependencies job.
- Use `--locked` in every CI Cargo command so an out-of-date lockfile fails.
- Update the lockfile in dedicated changes, such as Dependabot or Renovate pull
  requests, and review advisories and license changes in them.

## cargo-deny

Start from the bundled `deny.toml`:

- `advisories`: deny yanked crates and report unmaintained and unsound crates
  across the whole graph. Every ignore has a reason and an expiry date.
- `bans`: deny multiple versions and wildcards, ban `openssl` in favor of
  `rustls`, and enforce `[workspace.dependencies]` usage. Each `skip` names an
  exact version and a reason; avoid `skip-tree`.
- `bans.build`: inventory build-time code. Allow build scripts per crate.
- `sources`: crates.io only; unknown registries and git sources are denied.
- `licenses`: an explicit allow-list with per-crate exceptions instead of
  widening the global list. Private workspace crates are ignored.

Run `cargo deny check` locally and in CI. Run the advisories check on a daily
schedule too, so new advisories fail loudly without blocking unrelated pull
requests.

## Other controls

- `cargo audit bin <binary>` audits a shipped artifact; it is exact when the
  binary was built with `cargo auditable`. Do not run `cargo audit` on an
  untrusted project without `--file`, because a missing lockfile triggers
  resolution.
- `cargo vet` records reviews of third-party code under `supply-chain/`. Adopt
  it when the project handles secrets or ships to others: start with
  exemptions, import audits from trusted organizations, and shrink exemptions
  over time. Run `cargo vet --locked` in CI.
- Publish crates from CI with crates.io trusted publishing so no long-lived
  token exists. The first publish still needs a token stored in the keychain.
