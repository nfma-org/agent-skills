# Worked examples

These examples apply the canonical `R<n>` and `SR<n>` handles; they do not
define new rules.

## Credentialed question server

Request: a long-running local server that answers typed questions through a
vendor HTTP API. Agents call it over MCP. The API key lives in a password
manager.

SR1 map:

| Part              | Instances                                                                                                                                           |
| ----------------- | --------------------------------------------------------------------------------------------------------------------------------------------------- |
| Inbound adapters  | MCP over HTTP                                                                                                                                       |
| Service           | `Evaluation`: `evaluate(EvaluationRequest) -> Result<Verdicts, EvaluationError>`, `models() -> Result<Models, ModelsError>`                         |
| Domain types      | `State`, `QuestionName`, `Question` (yes/no, choice, score), `EvaluationRequest`, `Verdict`, `Probability`, `Models`, `Config`                      |
| Outbound ports    | evaluating questions; listing models; reading the API key                                                                                           |
| Outbound adapters | vendor HTTP adapter (HTTP client); password-manager adapter (CLI process runner); configuration-file adapter (file system)                          |
| Composition root  | `main`: reads configuration and the key through their adapters, builds the adapters (the vendor adapter builds its own HTTP client) and service once, then starts the inbound adapter |

Placement:

- The MCP adapter parses each tool call into an inbound DTO, rejecting a
  missing `state` or an unknown question type (`R5`, DTO row). It converts the
  DTO into `EvaluationRequest`, whose constructor rejects duplicate question
  names (`R5`, domain row), then calls `evaluate` (`R2`).
- The service checks that the requested model is one the configuration
  allows: a business rule that depends on configuration (`R5`, service row).
  It then calls the evaluating-questions port (`R3`).
- The HTTP adapter converts the request into the vendor's wire DTO, attaches
  the key, calls the client, and retries 429 and 529 within the deadline. It
  validates the response DTO's probabilities and converts them into `Verdict`
  values (`R4`).
- The password-manager adapter runs the CLI with the reference as its only
  argument and returns the key in a redacting wrapper. The composition root
  moves it into the HTTP adapter; neither the service nor the domain sees it
  (`R8`).
- In Rust, `Evaluation` and each outbound port are traits with one struct each
  (`R6`). The MCP integration test drives the real MCP adapter with an MCP
  client and a fake `Evaluation` (`R10`).

Wrong placements this design avoids:

- fetching the key inside the inbound adapter or the composition root's own
  code instead of an adapter (`R4`);
- retrying in the service (`R4`);
- passing the MCP request type to the service (`R3`);
- an inbound adapter that fetches data from the vendor and passes it to the
  service as plain values (`R2`).

## Maintained CLI with external devices

Request: add a durable synchronization CLI that reads configuration, calls a
remote catalog, stores a cursor, and reports progress.

The CLI argument parser is the inbound adapter: it parses flags into a DTO,
converts them into a `SyncRequest`, and calls the synchronization service. The
service decides what to fetch and when to advance the cursor. The catalog, the
cursor store, and the clock are outbound ports, each with its own adapter and
DTOs. Unit-test the service with fake ports, test the CLI adapter by running it
against a fake service, and test the catalog adapter against the real catalog.

## Focused change in an existing service

Request: fix a timezone bug in an invoicing worker.

Keep the fix as hard scope (`R1`). If the service reads the system clock
directly, add a clock outbound port and adapter, because the change touches that
code (`R3`). Report other violations you notice, such as a repository type in a
service signature, as findings without fixing them.

## Structural violation

Observed dependency: the pricing service imports a concrete SQL rate
repository.

This violates `R7`. Define a rates outbound port in domain types (`R3`, `R6`),
move the SQL code and its row DTOs into an outbound adapter (`R4`, `R9`), and
wire it in the composition root. Confirm the graph with a validator (`R12`).

## Disposable script near miss

Request: write a one-off local script that renames a known batch of files.

This is outside the skill. Use direct, safe file handling; do not invent
layers.
