# Rates vendor API

Base URL comes from configuration, for example `https://rates.example.com`.

## Get a rate

```http
GET {base}/v1/rate?from=EUR&to=USD
Authorization: Bearer <api key>
```

`200 OK`:

```json
{ "from": "EUR", "to": "USD", "rate": 1.0842 }
```

`rate` is a positive decimal number. `from` and `to` echo the request.

## Errors

| Status | Meaning                              | Retry?                                          |
| ------ | ------------------------------------ | ----------------------------------------------- |
| 400    | Malformed currency code              | No                                              |
| 401    | Missing or invalid API key           | No                                              |
| 404    | No rate for this pair                | No                                              |
| 429    | Rate limited                         | Yes, after the `Retry-After` seconds if present |
| 503    | Temporarily unavailable              | Yes, with backoff                               |

Error bodies are `{ "error": "<message>" }`.
