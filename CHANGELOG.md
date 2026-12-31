# Changelog

## 0.3.0 · 2026-12-31

### Upgrade

Back up each workspace with the previous release and stop all clients before upgrading. The first writable open migrates schema 1 to 2. Restart all clients on the same version. See [Setup](docs/setup.md) or [Kurulum](docs/kurulum.md).

### Handoffs and capture

- Check corrections to linked evidence across topics on both resume and save. New corrections must target their own topic. Handoffs can still use sources from other topics.
- Add explicit correction acknowledgment, preserving retry keys and the 50-source budget.
- Continue live capture after malformed or out-of-project records with visible gaps. Keep incomplete lines pending. Split long text into bounded parts.
- Add per-session error acknowledgment, configurable capture topics and a separate redacted workspace export.

### Search and storage

- Index message content alone. Add workspace aliases, prefix and partial fallback, and longer semantic queries.
- Rank structured code matches before applying the candidate limit. Treat short alphanumeric labels as ordinary words.
- Verify attachment ranges by block. Support read-only snapshot media and destinations without hard links.
- Allow idle MCP processes to release model and vector memory.

### Tooling

- Add CLI history, topics, workspace listing, event and attachment reads, and `--version`.
- Add an MIT license, package metadata, type checks, offline CI and both local-model test jobs.
- Publish [retrieval, latency and memory measurements](docs/benchmarks.md) and the [Turkish report](docs/olcumler.md).
