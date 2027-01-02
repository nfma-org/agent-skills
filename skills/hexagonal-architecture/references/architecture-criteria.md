# Architecture criteria

Apply this registry to every maintained program. The handles are the canonical
rule definitions for the bundle. Every rule is mandatory; none is satisfied by
naming alone.

## Vocabulary

| Term             | Responsibility                                                                                                                                                     |
| ---------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| Inbound adapter  | Receives input from an outside actor (HTTP, MCP, CLI, queue, scheduler, hook), turns it into domain objects, calls a service, and turns the result into a response |
| Service          | Performs business validation and orchestrates the business logic, including calls to outbound adapters through outbound ports                                      |
| Domain type      | Application-owned type that enforces its own invariants when constructed; no I/O, no serialization                                                                 |
| Outbound port    | Service-owned contract, in domain types only, for a capability outside the program                                                                                 |
| Outbound adapter | Implements an outbound port: turns domain objects into DTOs, calls a client, turns the response into domain objects, and owns resilience                           |
| DTO              | Adapter-owned type that mirrors one external format in one direction and validates value types and boundaries                                                      |
| Client           | Technology library used only inside an outbound adapter: HTTP client, SDK, database driver, process runner, file system API                                        |
| Composition root | Builds startup data and wires adapters to services; contains no logic                                                                                              |
| Startup data     | Validated configuration and everything built from it at the composition root; immutable until the process exits                                                    |
| Runtime data     | Values created for one request, event, or message and freed when it ends                                                                                           |

## Required flow

```mermaid
flowchart LR
  subgraph IA[Inbound adapter]
    r[read input] --> p[parse into DTO, validate] --> d1[DTO to domain]
  end
  subgraph S[Service]
    bv[business validation] --> o[orchestrate]
  end
  subgraph OA[Outbound adapter]
    t[domain to DTO] --> c[call client] --> pr[parse response DTO, validate] --> d2[DTO to domain]
  end
  d1 --> bv
  o -- outbound port --> t
  d2 --> o
```

## Rule registry

### R1 — Apply the layers to every maintained program

Every maintained program has inbound adapters, services, domain types,
outbound ports, outbound adapters, and a composition root. There is no
small-program exception. Only disposable scripts and non-coding work are out of
scope.

Treat the requested change as hard scope: new and touched code follows every
rule, but do not migrate unrelated code unless asked. Report untouched
violations you notice as findings.

Evidence: for the touched behavior, name each inbound adapter, service, domain
type, outbound port, outbound adapter, and the composition root, with file
locations.

### R2 — Inbound adapters translate and call; they never decide

An inbound adapter, in this order:

1. reads the input from its transport;
2. parses it into an inbound DTO and validates value types and boundaries,
   returning a protocol error or the DTO;
3. converts the DTO into domain objects, which enforce their own invariants
   (`R5`);
4. calls one service operation;
5. converts the service's domain result or error into a response DTO and
   writes it. Error messages are written deliberately for the caller; internal
   error text is never forwarded.

An inbound adapter never applies business rules, never calls an outbound
adapter or client, and never fetches data for the service.

Evidence: every inbound entry point follows the five steps; its only outward
call is one service operation.

### R3 — Services take and return domain types only

A service operation:

- takes domain objects as parameters and returns domain objects or a domain
  error. No DTO, client, transport, framework, or serialization type appears in
  any service signature;
- performs business validation: rules that span several objects or depend on
  state, configuration, or data fetched during the operation;
- orchestrates the business logic, including calling outbound ports to read,
  write, and notify;
- keeps business decisions in small, pure functions over domain values, so they
  are testable with plain values;
- obtains time, randomness, and identifiers through outbound ports or
  parameters, never from globals.

Evidence: service signatures list only domain types; each business rule is
located in a service or a pure function it calls.

### R4 — Outbound adapters own the conversation with the outside

An outbound adapter, in this order:

1. converts the domain objects it receives into a request DTO;
2. calls its client;
3. parses the response into a response DTO and validates value types and
   boundaries, returning an error or the DTO;
4. converts the DTO into domain objects and returns them to the service.

It owns every concern of that conversation: timeouts, retries and backoff,
circuit breakers, idempotency keys, rate limiting, authentication, and
pagination. It maps provider failures to the port's domain error variants plus
one opaque unexpected-failure variant. It never calls a service or another
adapter.

Every interaction with something outside the process lives in an adapter: HTTP,
command-line tools and child processes, files, databases, queues, the clock, the
operating system, secret stores, and configuration sources.

Evidence: no client type outside outbound adapters; each outbound adapter's
steps and resilience policy are locatable.

### R5 — Each layer validates only what it owns

| Layer              | Validates                                                                                 | Example                                              |
| ------------------ | ----------------------------------------------------------------------------------------- | ---------------------------------------------------- |
| DTO                | Value types and boundaries: presence, type, format, length, range, enumeration membership | `state` is a string of at most 64 KiB                |
| Domain constructor | The type's own invariants; an invalid domain value cannot exist                           | a probability is within 0 and 1; a name is not empty |
| Service            | Business rules across objects, state, configuration, or fetched data                      | the requested model is one the configuration allows  |

A bound can legitimately appear twice: as a DTO boundary at the edge and as a
domain invariant, such as a probability between 0 and 1. Business rules appear
only in services. A domain type's fields are private and its constructor
returns an error.

Evidence: each check is placed in the layer the table assigns; no business rule
outside a service.

### R6 — Declare ports where the language needs them up front

Services and outbound adapters are contracts with implementations. Declare
contracts according to the language:

- where introducing an interface later is a breaking change, declare it from
  the start: a contract for every service, consumed by inbound adapters, and a
  contract for every outbound port, consumed by services. In Rust, each is a
  trait plus the struct that implements it;
- where introducing an interface later is a non-breaking refactor, such as
  TypeScript or Java, use the concrete type until a second implementation
  exists, and substitute it in tests with the language's usual means.

The language bridge skill states which case applies. Name ports for their
purpose, such as evaluating questions, never for the technology behind them.

Evidence: contracts match the language rule; each inbound adapter and service is
testable with a substitute for the layer it calls.

### R7 — Keep dependencies pointing inward

- Domain types depend on nothing else in the program.
- Services depend on domain types and on the outbound ports they own.
- Inbound adapters depend on service contracts and domain types.
- Outbound adapters depend on the outbound ports they implement and on domain
  types, never on services or inbound adapters.
- Only the composition root depends on everything; it selects, builds, and
  wires, and contains no logic.
- No adapter depends on another adapter.

Enforce the direction with the module system wherever the language allows, so
the compiler or build rejects a wrong edge, and confirm it with `R12`.

Evidence: the module or package graph, plus review of public boundary types.

### R8 — Separate startup data from runtime data

| Kind         | Created                        | Lifetime                                                      | Examples                                                                                                                                                                                                        |
| ------------ | ------------------------------ | ------------------------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Startup data | Once, at the composition root  | Until the process exits; immutable or internally synchronized | Validated configuration (addresses, timeouts, limits, feature selection, resource locators, secret references) and what is built from it (adapters with the clients or pools their constructors build, compiled patterns, lookup tables, services) |
| Runtime data | Per request, event, or message | That unit of work; freed when it ends                         | DTOs, domain objects, results                                                                                                                                                                                   |

- Configuration is a domain type like any other. A configuration adapter reads
  each source into a DTO, which converts into the validated configuration.
  Fail fast at startup on invalid or missing values. Give each component only
  the values or objects it needs, never the whole configuration or an
  environment lookup.
- Keep only what was validated. File text, environment values, arguments,
  configuration DTOs, and a secret's plain-string form are dropped once the
  validated value exists.
- Treat what varies between deployments as configuration; keep wiring that
  never varies in code.
- Secrets are fetched through a secret-store adapter, held in a redacting,
  non-serializable wrapper, and exposed only inside the outbound adapter that
  uses them. Never place them in command-line arguments, environments passed to
  child processes, files, logs, errors, or serialized configuration.
- Build startup data once and share it by reference. Never construct clients,
  pools, compiled patterns, adapters, or services on the runtime path.
- An outbound adapter's constructor builds the client or pool it owns from the
  validated values it receives. The composition root passes those values and
  never names a client type. Adapters that share one pool or client live in
  one adapter package whose constructor builds it once and returns every
  adapter that uses it.
- State that must change at runtime, such as a cache, circuit breaker, or rate
  limiter, is explicit, bounded startup data with documented synchronization.
- Initialize compile-time or lazy constants only when initialization cannot
  fail; anything that depends on configuration or I/O belongs to the
  composition root.

Evidence: a map naming the startup and runtime types; no configuration,
environment, or secret reads outside the composition root and its adapters; no
raw configuration kept after validation.

### R9 — Cross each boundary with one DTO and one domain type

- Each adapter has its own DTOs: one per external format per direction. DTO to
  domain and domain to DTO conversions are required; they are never redundant
  mappers.
- No further intermediate types between a DTO and its domain type.
- Domain types never derive or implement serialization.
- Parse once: a value is validated where `R5` places it and never re-parsed or
  re-validated downstream.
- Pass runtime data across boundaries as borrowed or shared read-only views
  when the callee only reads it; transfer ownership only when the callee keeps
  it.
- Prefer zero-copy and allocation-free paths: size buffers from known limits
  and reuse startup-built buffers and pools.
- Bound every runtime resource, including queues, in-flight work, batch sizes,
  retries, payload sizes, and buffers, and state the overload behavior.

Evidence: for each direction, name the source type, conversion, target type
and rejection path. Trace one parse per external message, not one per layer.
For startup input, show where the raw value and its DTO are discarded.

### R10 — Test every layer at its own boundary

| Level                | Subject                                                       | Substitutes                                                                                                                                  |
| -------------------- | ------------------------------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------- |
| Unit                 | Each domain type, DTO validation, DTO conversion, and service | Services use fakes of their outbound ports; nothing else is doubled                                                                          |
| Inbound integration  | Each inbound adapter through its real protocol                | A real protocol client calls the adapter, wired to a fake service                                                                            |
| Outbound integration | Each outbound adapter against the real downstream             | None                                                                                                                                         |
| Outbound resilience  | Each outbound adapter's retries, timeouts, circuit breaking   | A local stand-in producing the failures the real service cannot produce on demand, such as 429, 5xx, slow responses, and dropped connections |
| End to end           | The fully wired program                                       | None; the happy path of every operation                                                                                                      |

Prefer property-based tests over examples where a property can be stated, run
mutation testing on domain, DTO, and service code, and cover every supported use
case in the integration tests. Never mock a client library; substitute only
contracts the program owns.

Keep test doubles and local stand-ins outside the production dependency graph.
Verify who imports them, not just what they are called. A local stand-in
exercises resilience, not interoperability with the real provider.

Evidence: report build, test and integration results separately. The inbound
and unit suites need no production services. If the environment blocks a
boundary, identify the unverified behavior; do not claim a pass.

### R11 — Name code by purpose and scope

Name each module, file, type, function, and configuration section for the
capability, policy, conversation, or adapter it implements. Do not create or
expand `misc`, `util`, `utils`, `helper`, `helpers`, `common`, or similar
catch-all containers. Within each layer, organize by feature.

Evidence: every touched code unit has one stated responsibility and a
purpose-bearing name.

### R12 — Fail closed on structural proof

Derive dependency rules from this registry, not from the current graph. Use a
deterministic, language-appropriate validator and keep concrete source and
target evidence. Treat unresolved imports, unmatched roles, and analyzer blind
spots as failures or explicit evidence gaps. A clean graph proves only the
declared dependencies; it does not prove `R2`–`R5` or `R10`.

Evidence: pinned tool identity, reviewed configuration, deterministic report,
and relevant limitations.

## Common false assurances

- Folders named `adapters`, `services`, or `domain` do not satisfy any rule by
  themselves.
- An inbound adapter that fetches data and hands the service plain values
  violates `R2` and `R3`.
- A service signature containing a DTO, client, request, or response type
  violates `R3`.
- Retries, timeouts, or idempotency handling in a service violate `R4`.
- A domain type with public fields, or one that derives serialization, violates
  `R5` or `R9`.
- A business rule outside a service violates `R5`.
- A Rust service or outbound adapter without a trait violates `R6`.
- Secret fetching, configuration reading, or logic in the composition root
  outside an adapter violates `R4` or `R7`.
- Configuration objects, environment lookups, or secrets reachable from runtime
  code violate `R8`.
- Rules generated to accept the current graph, or graphs with unresolved edges,
  do not satisfy `R12`.
