# Edges, configuration, and data tiers

Rust realization of the `hexagonal-architecture` rules `R4` and `R8`–`R9`, on
the crate layout from `hexagonal-architecture-rust`. Use it when a
change touches `main`, startup, configuration, secrets, port traits, adapters,
or types on the runtime path.

## Contents

1. Keep one thin entry point and one assembly
2. Parse configuration once
3. Load secrets once and keep them contained
4. Build startup data once
5. Express ports and adapters
6. Keep the runtime path allocation-free by default
7. Review checklist
8. Primary sources

## 1. Keep one thin entry point and one assembly

`main` calls the configuration adapter, builds the application once, and runs it. It holds
no policy and no third-party wiring that could live in assembly code tests can
reuse.

```rust
#[tokio::main]
async fn main() -> anyhow::Result<()> {
    let config = config_adapter::load().await?;
    let app = App::build(config).await?;
    app.run_until_stopped().await
}
```

- `App::build(Config) -> Result<App, StartupError>` fetches secrets through the
  secret-store adapter, builds adapters and services, and returns a value that
  owns them. It is the only place that names concrete adapters, and it makes no
  decisions of its own.
- `run_until_stopped(self)` owns the inbound adapters and the shutdown path.
- Libraries never assemble themselves; only binaries have an assembly.
- Do not use global mutable singletons. Use `std::sync::LazyLock` (Rust 1.80+)
  only for constants whose initialization cannot fail; a panicking initializer
  poisons every later access.

## 2. Parse configuration once

- One configuration adapter owns every source: files, environment, and
  command-line flags. No other module calls `std::env::var`, reads
  configuration files, or loads `.env` files.
- Deserialize into a raw DTO, validate it, then convert into typed values
  such as `Duration`, `NonZeroU32`, `SocketAddr`, parsed URLs, and domain
  newtypes. Fail at startup with an error that names the key, never the value.
- Give each component only its own settings, by value, at construction.
  Components never hold the whole `Config`.
- Raw configuration structs may derive `Deserialize`; validated domain types do
  not.
- Consume the DTO with `TryFrom<RawConfig>` or, if relative paths need the
  source directory, `raw.into_config(base_dir)`. Keep only the validated,
  immutable `Config`; drop raw inputs and source text at startup.
- A secret's reference, such as a password-manager item path, is configuration.
  The secret's value is not.

## 3. Load secrets once and keep them contained

- Fetch each secret at startup through a secret-source adapter: an OS keychain,
  a password manager, or a mounted file. Never read secrets from environment
  variables, and never pass them as command-line arguments or child-process
  environment.
- When a helper process supplies the secret, pass it only the reference as an
  argument, capture its stdout through a pipe, and drop and wipe intermediate
  buffers with `zeroize`.
- Store values as `secrecy::SecretString` or `secrecy::SecretBox<T>`. Move each
  secret into the one adapter that uses it; do not clone it.
- Call `expose_secret()` only on the line that consumes it, such as building an
  authorization header. Mark such headers sensitive with
  `http::HeaderValue::set_sensitive(true)`.
- Never put a secret, or a type containing one, into `Debug` or `Display`
  output, errors, `tracing` fields, `format!` output, or serialized data.
- In processes that hold secrets, disable core dumps where the platform allows.
- Model rotation as an outbound port that yields the current credential instead of
  mutating a loaded value.

## 4. Build startup data once

- Construct HTTP clients and connection pools in the constructor of the
  adapter that owns them, from validated configuration; `App::build` calls
  that constructor once and never names the client type. Adapters that share
  one pool or client live in one adapter crate whose constructor builds it
  once and returns every adapter that uses it.
- Construct compiled patterns, lookup tables, parsed base URLs, and constant
  header maps during `App::build`, then never on the runtime path.
- Share them by reference. Wrap in `Arc` only when the type is not already a
  cheap handle; `reqwest::Client` and most pools are reference-counted
  internally, so do not double-wrap them.
- Store immutable startup text as `Box<str>` or `Arc<str>`, not `String`.
- Make runtime-mutable shared state, such as a cache or rate limiter, explicit
  startup data with a size bound and documented synchronization.

## 5. Express ports and adapters

```rust
// <app>-ports: outbound port, domain types only.
pub trait QuestionEvaluator: Send + Sync + 'static {
    fn evaluate(
        &self,
        request: &EvaluationRequest,
    ) -> impl Future<Output = Result<Verdicts, EvaluatorError>> + Send;
}

// <app>-service: the service contract inbound adapters depend on.
pub trait Evaluation: Send + Sync + 'static {
    fn evaluate(
        &self,
        request: EvaluationRequest,
    ) -> impl Future<Output = Result<Verdicts, EvaluationError>> + Send;
}

pub struct EvaluationService<E> {
    evaluator: E,
}

impl<E: QuestionEvaluator> Evaluation for EvaluationService<E> {
    async fn evaluate(&self, request: EvaluationRequest) -> Result<Verdicts, EvaluationError> {
        check_business_rules(&request)?;
        Ok(self.evaluator.evaluate(&request).await?)
    }
}
```

- Spell public port methods as `fn … -> impl Future<Output = …> + Send` so every
  adapter's future can cross threads. A bare `async fn` in a public trait
  cannot promise `Send` and triggers the `async_fn_in_trait` lint.
  Implementations may still use `async fn`. `trait_variant::make` can generate a
  `Send` variant. Return type notation is not stable; do not depend on it.
- Make inbound adapters generic over service traits and services generic over
  port traits, for static dispatch. When the adapter
  is selected at runtime from a closed set, prefer an enum over the adapters.
  Use `dynosaur` when the set is open. Avoid `async_trait` on the runtime path,
  because it boxes every call.
- Name ports for their purpose, and keep vendor types out of their signatures.
- Define one error enum per port operation with `thiserror`: the variants the
  application acts on, plus one opaque unexpected-failure variant that holds a
  boxed source. Outbound adapters map provider errors into it. Inbound adapters
  map service errors to protocol errors with hand-written public messages.
- Retries, backoff, timeouts, circuit breakers, and idempotency keys live in
  the outbound adapter, as startup-built state where they keep state.
- Keep domain fields private. Adapters use public invariant-checking domain
  constructors, including for stored values. Expose views with `AsRef`
  rather than `Deref`.

## 6. Keep the runtime path allocation-free by default

Design the per-request path to allocate only what the data itself requires. This
is a design rule, not a late optimization.

- Read into reused buffers. `BytesMut` and `Vec::clear` keep their capacity;
  freeze to `bytes::Bytes` to share without copying.
- Deserialize by borrowing from the input buffer with `serde_json::from_slice`,
  using `&'a str` for strings known to be unescaped and `#[serde(borrow)]
Cow<'a, str>` for strings that may be escaped. Use `DeserializeOwned` only for
  stream readers.
- Serialize directly into a reused writer with `serde_json::to_writer`, not
  `to_string` followed by a copy.
- Build text with `write!` into a reused `String` instead of `format!`; use
  `Cow<'static, str>` for messages that are mostly literals.
- Size collections with `with_capacity` from known limits. Use `SmallVec` or
  `ArrayVec` for short bounded lists and `Box<[T]>` for fixed-size results.
- Keep iterator and stream pipelines lazy. `extend` reused buffers instead of
  collecting intermediates.
- Pass `&T`, `&[T]`, and `&str` across function and port boundaries; never clone
  request data to satisfy a signature. `Arc::clone` is a reference-count bump,
  not an allocation.
- Do not box futures per call (`Box::pin`, `dyn Future`, `async_trait`) on the
  runtime path.
- Make allocation behavior observable: count allocations per request with
  `dhat` or a counting global allocator, and treat increases as regressions.
  That test code belongs to `test-rust`.

Keep ports even on hot paths; pay a translation cost when the alternative is a
vendor type in the core.

## 7. Review checklist

- Is `main` limited to configuration, assembly, and run?
- Is all configuration read and typed in one module, with no later environment
  or file reads?
- Do secrets come from a secret store, live in `secrecy` types, and stay inside
  one adapter, with no environment, argument, log, or error exposure?
- Are clients and pools built once by their adapter's constructor, patterns and
  tables built once at startup, and is raw configuration dropped once
  validated?
- Is every service and outbound port a purpose-named trait with `Send`-bounded
  `impl Future` methods, per-operation errors, and no vendor or DTO types?
- Is dispatch static unless runtime selection requires otherwise?
- Does the runtime path parse once, borrow, reuse buffers, avoid per-call boxing,
  and stay bounded?

## 8. Primary sources

- [Master hexagonal architecture in Rust](https://www.howtocodeit.com/guides/master-hexagonal-architecture-in-rust)
- [Announcing `async fn` and return-position `impl Trait` in traits](https://blog.rust-lang.org/2023/12/21/async-fn-rpit-in-traits.html)
- [Return type notation project goal](https://goals.rust-lang.org/2026/rtn.html)
- [`dynosaur`](https://docs.rs/dynosaur/latest/dynosaur/)
- [`secrecy`](https://docs.rs/secrecy/latest/secrecy/)
- [Serde lifetimes](https://serde.rs/lifetimes.html)
- [`bytes`](https://docs.rs/bytes/latest/bytes/)
- [The Rust Performance Book: heap allocations](https://nnethercote.github.io/perf-book/heap-allocations.html)
- [`std::sync::LazyLock`](https://doc.rust-lang.org/std/sync/struct.LazyLock.html)
- [Zero To Production: `startup.rs`](https://github.com/LukeMathWalker/zero-to-production/blob/main/src/startup.rs)
- [Rust API Guidelines: flexibility](https://rust-lang.github.io/api-guidelines/flexibility.html)
- [OWASP Secrets Management Cheat Sheet](https://cheatsheetseries.owasp.org/cheatsheets/Secrets_Management_Cheat_Sheet.html)

Retrieved 2026-12-07. Recheck when return type notation stabilizes, when the
repository MSRV drops below 1.80, or when `secrecy` or `dynosaur` publish a new
major version.
