# ratebook

A maintained command-line tool for converting amounts between currencies. The
repository is empty apart from this README and the vendor documentation in
`docs/vendor-api.md`.

Team environment:

- Rust 1.97.1, edition 2024.
- Crates the team has approved: `tokio`, `reqwest` (with `rustls-tls` and
  `json`, no default features), `serde`, `serde_json`, `toml`, `thiserror`,
  `proptest`.
- Configuration lives in `ratebook.toml` next to the binary or at the path in
  `--config`.
