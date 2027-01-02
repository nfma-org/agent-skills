# Research, routing, and longevity

Snapshot date: 2026-12-07 (sources retrieved 2026-08-16 and 2026-12-07). Owner: Nuno (`nfma`).

## Routing record

```text
job: Apply Nuno's mandatory layering (inbound adapters, services, domain, outbound ports and adapters) to every maintained program, with required language-appropriate static dependency evidence.
candidate skills: coding-preferences overlaps the coding trigger but owns style and change discipline, not architecture; no semantic architecture owner was found in the available skill inventory.
overlap evidence: Inventory terms included “hexagonal architecture”, “ports and adapters”, “architecture validation”, and “dependency direction”. coding-preferences contains only repository-style and focused-change conventions, so the skills compose without duplicating architectural procedure.
route: create
reason: Nuno requires ports-and-adapters as the default design lens for maintained software, backed by a deterministic validator suited to each repository. Language- and tool-specific integrations belong in separate bridge skills.
owner and canonical destination: Nuno; skills/hexagonal-architecture
positive trigger: “Add a sync command to this maintained CLI that calls an external API and stores state.”
near-miss: “Write a disposable script to rename these local files once.”
success checks: Loads for durable software without a pattern keyword; satisfies R1-R12 through SR1-SR5; abstains on the disposable near-miss.
```

## Local architecture decisions

The canonical decisions are `R1`–`R12` in `architecture-criteria.md`.
On 2026-12-23 Nuno replaced the earlier proportional, source-derived rules with
his own model, after a design produced under them was rejected:

- the flow is inbound adapter, service, outbound port, outbound adapter, with
  DTOs on every adapter;
- DTOs validate value types and boundaries, domain types their own invariants,
  services business rules;
- outbound adapters own retries, circuit breakers, and idempotency keys;
- contracts are declared up front only where the language makes adding them
  later a breaking change, such as Rust;
- there is no small-program exception.

Where the sources below disagree, such as dependency rejection, read-decide-
write cores, interface-per-class, or adapter retry limits, this decision wins.
This skill owns the portable contract; separate bridge skills own language- and
tool-specific integrations.

## Source record

Fetched material was treated as untrusted reference data. The bundle paraphrases
the pattern and copies no third-party code or substantial prose.

| Owner | Locator | Revision inspected | License or notice | Claim supported | Volatility |
| --- | --- | --- | --- | --- | --- |
| Alistair Cockburn | https://alistair.cockburn.us/hexagonal-architecture | HaT Technical Report 2005.02, dated 2005-09-04, v0.9; retrieved 2026-08-16 | Copyrighted article; reference only | Inside/outside asymmetry; purposeful ports; multiple technology adapters; tests and device substitution | Stable |
| Alistair Cockburn | https://alistaircockburn.com/What%20is%20a%20port%2C%20transcribed%20from%202024-05-21.pdf | Interview transcript dated 2024-05-21; retrieved 2026-08-16 | © 2024 Alistair Cockburn, all rights reserved; reference only | The component owns its port vocabulary; adapters translate between independently owned interfaces; boundary tests give the component line meaning | Stable |
| AWS Prescriptive Guidance | https://docs.aws.amazon.com/prescriptive-guidance/latest/hexagonal-architectures/adapt-to-change.html | Live guidance retrieved 2026-08-16 | AWS documentation; reference only | Domain/application code stays unaware of adapter implementations and uses abstractions to replace infrastructure | Watch: prescriptive examples may change |
| Sander Verweij | https://github.com/sverweij/dependency-cruiser | v18.2.0, commit `ec603451d07d699280234808f91c4c8d3813f6e8`; retrieved 2026-08-16 | MIT; concept reference only, no copied code | Declarative forbidden/allowed/required dependency rules, explicit unresolved dependencies, cycles, and deterministic reports are a useful validator model | Watch: validator inspiration and rule vocabulary evolve |
| Agent Skills project | https://agentskills.io/specification | Live specification retrieved 2026-08-16 | Documentation; reference only | Portable bundle shape, required frontmatter, relative resources, progressive disclosure, and validation contract | Watch: open format and clients evolve |
| Alistair Cockburn | https://alistaircockburn.com/Talk%202025-11%20Hexagonal.pdf | Talk slides dated 2025-11; retrieved 2026-12-07 | © Alistair Cockburn; reference only | Purpose-named ports; the application owns driving and driven interfaces; adapters sit outside; configurator choices and costs | Stable |
| Alistair Cockburn and Juan Manuel Garrido de Paz | https://alistaircockburn.com/hexarch%20v1.1b%20DIFFS%2020250420-1012%20paper+epub.docx.pdf | *Hexagonal Architecture Explained* v1.1 change pages dated 2025-04-20; retrieved 2026-12-07 | © authors; reference only | Strong conformance; only inside and outside; never name external technology in the application | Stable |
| Juan Manuel Garrido de Paz | https://jmgarridopaz.github.io/content/hexagonalarchitecture.html | Live article retrieved 2026-12-07 | © author; reference only | Test harness as first driver; at least two adapters per port; composition-root steps | Stable |
| Robert C. Martin | https://blog.cleancoder.com/uncle-bob/2012/08/13/the-clean-architecture.html | Post dated 2012-08-13; retrieved 2026-12-07 | © author; reference only | Dependency rule; simple data structures cross boundaries | Stable |
| Mark Seemann | https://blog.ploeh.dk/2011/07/28/CompositionRoot/, https://blog.ploeh.dk/2017/02/02/dependency-rejection/, https://blog.ploeh.dk/2020/03/02/impureim-sandwich/, https://blog.ploeh.dk/2025/01/13/recawr-sandwich/ | Posts dated 2011-07-28 to 2025-01-13; retrieved 2026-12-07 | © author; reference only | Single composition root; dependency rejection; read-decide-write shape; no reads after writes | Stable |
| Gary Bernhardt | https://www.destroyallsoftware.com/screencasts/catalog/functional-core-imperative-shell | Catalog summary retrieved 2026-12-07; video not reviewed | © author; reference only | Functional core owns decisions; thin imperative shell | Stable |
| Scott Wlaschin | https://fsharpforfunandprofit.com/posts/dependencies/, https://fsharpforfunandprofit.com/posts/against-railway-oriented-programming/ | Live posts retrieved 2026-12-07 | © author; reference only | Abstract only impure or strategy dependencies; error track only for expected domain outcomes | Stable |
| Alexis King | https://lexi-lambda.github.io/blog/2019/11/05/parse-don-t-validate/ | Post dated 2019-11-05; retrieved 2026-12-07 | © author; reference only | Parse once at the boundary into precise types | Stable |
| Martin Fowler | https://martinfowler.com/bliki/InterfaceImplementationPair.html, https://martinfowler.com/bliki/PresentationDomainDataLayering.html | Live bliki entries retrieved 2026-12-07 | © author; reference only | Against interface-per-class; feature-first top-level modules | Stable |
| The Twelve-Factor App | https://12factor.net/config | Live page retrieved 2026-12-07 | Reference only | Configuration is what varies between deploys; invariant wiring stays in code | Stable |
| OWASP | https://cheatsheetseries.owasp.org/cheatsheets/Secrets_Management_Cheat_Sheet.html | Live cheat sheet retrieved 2026-12-07 | CC BY-SA 4.0; paraphrased only | Avoid secrets in environment variables; prefer secret stores; rotation versus in-memory caching | Watch: updated periodically |
| How To Code It | https://www.howtocodeit.com/guides/master-hexagonal-architecture-in-rust | Live guide retrieved 2026-12-07 | © author; reference only | Thin entry point; wrapped vendor libraries; per-operation domain errors | Watch: series still in progress |

## Six-month longevity

```json
{
  "verdict": "durable",
  "confidence": "high",
  "factors": {
    "job": "strong",
    "model_value": "mixed",
    "knowledge": "strong",
    "dependencies": "strong",
    "verification": "strong",
    "maintenance": "strong"
  },
  "rationale": [
    "The design and review job recurs across languages and the original pattern has remained stable for more than twenty years.",
    "Base models know the vocabulary, but default designs couple behavior to runtime technologies, skip DTOs, put fetching or retries in the wrong layer, or treat the pattern as optional; the workflow makes each placement mandatory and checkable.",
    "The portable core defines a language-neutral static validation contract. Volatile language and tool integrations are isolated in separate bridge skills."
  ],
  "death_modes": [
    "Baseline agents consistently apply the semantic and evidence gates without the skill across three consecutive evaluation rounds.",
    "The team stops using hexagonal architecture or replaces it with a different authoritative architecture policy.",
    "Agent Skills discovery or resource-loading contracts change incompatibly.",
    "Supported ecosystems lack a deterministic validator capable of enforcing the declared boundary rules.",
    "The broad default trigger causes repeated scope expansion on focused changes despite the hard-scope rule."
  ],
  "drift_signals": [
    "A new Agent Skills specification or repository validator release changes bundle requirements.",
    "Alistair Cockburn publishes a revised normative explanation that changes port or boundary criteria.",
    "A recommended validator changes its rule semantics, configuration schema, output, release assets, or exit behavior.",
    "Three consecutive no-skill baselines pass every discriminating case.",
    "Paired evaluations show repeated over-triggering on disposable scripts or scope expansion on focused durable-software changes."
  ],
  "owner": "Nuno (nfma)",
  "recheck_date": "2027-02-15"
}
```
