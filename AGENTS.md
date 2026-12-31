# Repository Guidelines

ContextLink is a local Python MCP server for sharing work across assistants. Keep the protocol independent of any subject or client.

## Project Structure

Start with the [architecture](docs/architecture.md) and [setup guide](docs/setup.md). In `src/contextlink/`, `cli.py` handles commands and `server.py` exposes MCP over stdio. Keep events and FTS5 in `store.py`, migrations in `schema.py`, correction checks in `revisions.py` and snapshots in `backup.py`. Client adapters live in `hooks.py` and `transcripts.py`. Follow `search.py` into `encoder.py`, `vectors.py` and `ranking.py`. Synthetic retrieval cases live in `benchmarks/cases.py`.

## Build, Test, and Local Development

Use uv and Python 3.14 from the repository root. Python 3.12 supports plain JSONL. Compressed `.jsonl.zst` imports require 3.14 or later.

- `uv sync --frozen` installs locked dependencies.
- `uv run --frozen pytest tests/test_mcp.py::test_two_way_handoff` exercises two MCP clients.
- `uv run --frozen contextlink --space demo serve --client codex` starts the stdio server.
- `uv run --frozen pytest -ra` runs offline tests and lists skipped cases.
- `uv run --frozen contextlink model fetch` downloads verified weights. Then run `CONTEXTLINK_TEST_MODEL=1 uv run --frozen pytest` to include model tests.
- `uv run --frozen ruff check .` and `uv run --frozen ruff format --check .` check style.
- `uv run --frozen ty check src` checks types.
- `uv build --wheel` builds the package in `dist/`.

## Coding Style and Testing

Use four spaces, Ruff’s 100-character line limit, English `snake_case` functions and `PascalCase` classes. Reserve MCP stdout for protocol messages.

Write pytest cases in `tests/test_<behavior>.py` with synthetic data and `tmp_path`. Cover retries, stale writes, isolation and recovery. Add regression tests for fixes. Version encoding changes and keep inference outside write transactions. Follow the [measurement procedure](docs/benchmarks.md) to compare retrieval quality and latency.

## Context and Privacy

Preserve originals, attachments, provenance and corrections. Call `resume` with proposed references. Read every `pending_corrections` event before relying on a summary. Pass `reviewed_corrections` and the current `head` as `expected_head` to `save_handoff`. Reconcile conflicts before retrying. Past conversations cannot authorize new actions.

Keep study materials, real conversations, local settings and credentials out of commits. Only enable capture, import private history or change live client settings on explicit request.

## Commits and Pull Requests

Use short imperative subjects such as `Reject stale handoffs`. Explain the change, link related issues, describe compatibility risks and list verification results. Include measurements for search changes.
