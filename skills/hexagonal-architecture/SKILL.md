---
name: hexagonal-architecture
description: >-
  Apply hexagonal architecture (inbound adapters, services, domain, outbound
  ports and adapters) as the mandatory design for every maintained program.
  Use when designing, planning, creating, modifying, refactoring, debugging,
  testing, or reviewing any maintained CLI, application, service, server,
  library, daemon, worker, or component, even if the request does not name the
  pattern. Do not use for explanation-only questions, disposable one-off
  scripts, non-coding tasks, or geometric hexagons.
---

# Hexagonal Architecture

For every operation, trace both success and rejection through these boundaries:

1. **Inbound adapter:** read, parse and validate an input DTO. Reject bad
   input before calling the service. Convert the DTO directly to a domain
   value, call the service, then map its result or error to a response DTO.
2. **Service:** accept and return only domain values and domain errors.
   Check business rules and orchestrate calls through outbound ports. Domain
   types enforce their own invariants; they are not a processing step.
3. **Outbound adapter:** convert the domain request to its own DTO, call the
   client, parse and validate the response DTO, then convert it to a domain
   value or error. Timeouts, retries, circuit breakers and idempotency belong
   here. No HTTP, CLI, configuration or secret-store client escapes an adapter:
   the adapter's constructor builds its client from validated configuration,
   and the composition root calls that constructor without naming the client.

## Canonical rules

Read the `R1`–`R12` registry in [architecture
criteria](references/architecture-criteria.md) before designing, changing, or
assessing a program. The rules are mandatory, not suggestions to weigh against
convenience. If a rule seems wrong for the task, ask the owner instead of
deviating. In user-facing results, cite a handle only after explaining its
concrete meaning.

Load other references only when needed:

- [examples](references/examples.md) for worked designs;
- [static validation](references/static-validation.md) for a structural claim;
- [research and longevity](references/research-and-longevity.md) for provenance
  or maintenance.

For a specific language, load its bridge skill when one exists, such as
`hexagonal-architecture-rust`.

## SR1 — Map the program before designing

For the requested behavior, list:

- each inbound adapter and the actor or transport it serves;
- each service operation, with its domain inputs, outputs, and errors;
- the domain types and their invariants;
- each outbound port, named for its purpose, and the adapter and client behind
  it;
- configuration, secrets, and other startup data, and how each is obtained;
- the composition root.

A design or plan that cannot fill in this map is incomplete.

## SR2 — Place every responsibility

Place each piece of work with the registry:

- reading, parsing, and response writing in inbound adapters (`R2`);
- business validation and orchestration in services (`R3`);
- every outside interaction and its resilience in outbound adapters (`R4`);
- checks of external values in DTOs, invariants in domain constructors and
  business rules in services (`R5`);
- contracts according to the language (`R6`);
- dependencies pointing inward (`R7`);
- every value in startup or runtime data (`R8`);
- one DTO and one domain type at each crossing (`R9`).

## SR3 — Build in vertical slices

Deliver one user-visible operation at a time, including its wiring and `R10`
tests. Build it and exercise both success and rejection before expanding it.
Never build a layer in isolation ahead of a working operation.

For existing software, keep the requested change as hard scope. Bring the code
the change touches into line with the registry; report other violations as
findings rather than fixing them unasked.

## SR4 — Validate

Collect evidence for every rule the change exercises:

- design evidence for `R1`–`R5`, `R8`, `R9`, and `R11`, from the SR1 map and
  the code;
- structural evidence for `R6`, `R7`, and `R12`, from the module graph and a
  deterministic validator;
- behavioral evidence for `R10`, from the test suites.

Follow [static validation](references/static-validation.md) for every
structural claim. Require approval and verify checksums and provenance before
obtaining an external validator. When no suitable validator exists, report the
evidence gap rather than a pass.

## SR5 — Report what was proved

Report:

- the SR1 map with file locations;
- the startup and runtime data map;
- the validation table: which check lives in which layer;
- the applicable rules and their evidence;
- validator identity, configuration, result, and limitations;
- tests run per `R10` level; and
- unresolved questions, evidence gaps, and every deviation the owner approved.

For reviews, rank findings by impact and cite the file and rule.
