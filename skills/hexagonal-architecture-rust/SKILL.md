---
name: hexagonal-architecture-rust
description: >-
  Bridge language-neutral hexagonal architecture into Rust module boundaries
  and deterministic hav validation. Use alongside the hexagonal-architecture
  skill when implementing or reviewing ports and adapters in a Cargo workspace,
  writing or auditing hav.toml, making a Rust dependency-direction claim, or
  investigating a Rust boundary violation. Do not use for non-Rust repositories
  or Rust work with no hexagonal boundary or structural-validation concern.
---

# Hexagonal Architecture for Rust

Keep the language-neutral `hexagonal-architecture` skill authoritative for
boundary semantics, scope, dependency direction, and evidence quality. This
bridge owns only the Rust mapping and the pinned validator integration.

## Compose the skills

Load and apply `hexagonal-architecture` first. If it is unavailable, report the
missing semantic owner rather than reconstructing its rules here. Use its
canonical `R<n>` and `SR<n>` handles in internal reasoning, but explain the
task-specific meaning before citing them in user-facing results.

Keep the requested change as hard scope: the code it adds or touches follows
the layout below; report other deviations as findings.

## Map the layers to crates

In Rust, adding a trait later is a breaking change, so `R6` applies in full:

- every service is a trait plus one struct implementing it, and inbound
  adapters depend on the trait;
- every outbound port is a trait, plus one struct per outbound adapter
  implementing it;
- spell trait methods as `fn … -> impl Future<Output = …> + Send` and make
  inbound adapters and services generic over the traits they call.

Give each layer its own crate so the compiler enforces `R7`:

| Crate                   | Contains                                       | May depend on                            |
| ----------------------- | ---------------------------------------------- | ---------------------------------------- |
| `<app>-domain`          | domain types, invariants, domain errors        | no other workspace crate                 |
| `<app>-ports`           | outbound port traits, in domain types          | domain                                   |
| `<app>-service`         | service traits and structs                     | domain, ports                            |
| `<app>-inbound-<name>`  | one inbound adapter and its DTOs               | service, domain, its transport libraries |
| `<app>-outbound-<name>` | one outbound adapter, its DTOs, and its client | ports, domain, its client                |
| `<app>` (binary)        | composition root only                          | every crate above                        |

The ports have their own crate because the services own them but outbound
adapters must not see service code; a shared crate would hide that edge from
the compiler.

## Choose the conversion before writing the handler

Keep each implementation in the adapter that owns the DTO. Only DTOs serialize.
For every direction ask: **does the conversion need data beyond its input?**

| Input | Required conversion |
| --- | --- |
| DTO alone, can fail | `impl TryFrom<ArgsDto> for Request` or `impl TryFrom<ConfigDto> for Config` |
| Input alone, cannot fail | `impl From<&Reply> for ResponseDto` or `impl From<&Query> for VendorRequestDto` |
| DTO plus independent context | `response.into_rate(&query)` checks the returned pair against the requested pair and returns `Result<Rate, …>` |

The first two rows are mandatory, not alternatives to a method taking only
`self`. A conversion that calls a fallible constructor still needs `TryFrom`,
even after DTO validation. Do not invent a context parameter to avoid it.

For a CLI, split transport options such as output format from the request DTO.
Keep the options in the adapter and call `Request::try_from(args)?` before
calling the service. At startup, call `Config::try_from(document)?` in the
configuration adapter and discard the document. For a response requiring
context, pass only the relevant request data, not a client, service or entire
configuration.

Check external syntax and bounds on the DTO. Construct domain values through
their validating constructors. No conversion does I/O or decides business
rules. Test both a rejected DTO and an invariant violation; neither may reach
the service.

## Compile and test each vertical slice

- Put every test under the owning crate's `tests/`, never inline in `src/`.
  Put shared service and port fakes in `<app>-fakes`; a protocol stand-in
  can live in `<app>-<protocol>-stand-in`. These are `publish = false`
  libraries used only through `[dev-dependencies]`, never normal, build or
  binary dependencies. They do not count as production adapters.
- Check every imported crate and derive macro against the consuming member's
  manifest. A `[workspace.dependencies]` entry alone does not import it.
  Use a normal dependency for `src/` and a dev dependency for test-only use.
- For opaque or secret success values, assert the error variant with
  `assert!(matches!(result, Err(InvalidKey::Empty)))`. Comparing a whole
  `Result` requires equality on both variants; `unwrap_err` requires `Debug`
  on success. Never expose secret contents just to satisfy test bounds.
- Build the test targets with `cargo test --workspace --no-run`, fix compiler
  errors, then run `cargo test --workspace`. Apply the project's locked and
  offline policy. Fix errors without deleting tests or weakening checks.
  If no build evidence is available, report it as unverified.

## Validate only when the claim requires it

Read [the pinned hav profile](references/validator.md) when the base skill
requires structural evidence or the task explicitly asks for hav. Review the
configuration before execution. Require approval before downloading a binary,
then verify both checksum and provenance.

Treat exit `0` as evidence only for the configured, analyzable edges. Treat
violations as findings and any configuration or analysis failure as an evidence
gap. Combine the report with semantic and behavioral evidence from the base
skill.

## Report the bridge evidence

Report:

- the Rust roles and patterns actually matched;
- the reviewed rules and narrow exceptions;
- validator version, command, exit state, and deterministic findings;
- analysis unknowns and documented blind spots; and
- the separate semantic and behavioral evidence supporting the conclusion.
