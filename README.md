# ContextLink

**English** · [Türkçe](README.tr.md)

ContextLink lets you start a task in Codex, continue it in Claude Code, and switch back. It runs locally as a Python server for the Model Context Protocol (MCP). Other MCP clients can use the same workspace to read handoff summaries, original messages, attachments, and corrections.

Suppose a report’s publication date changes after one assistant writes a summary. The next assistant can follow the correction back to the original decision. If another client adds information while a handoff is being prepared, ContextLink rejects the stale summary so the author can review the update.

**Guides in Turkish** · [Setup and operations](docs/kurulum.md) · [Architecture and design decisions](docs/mimari.md) · [Tests and benchmarks](docs/olcumler.md)

## Quick start

Use [uv](https://docs.astral.sh/uv/), Python 3.14, and SQLite with FTS5 enabled. Run these commands from the repository root.

```sh
uv sync --frozen
uv run --frozen pytest tests/test_mcp.py::test_two_way_handoff
```

The test starts two MCP server processes that share a temporary database. It checks that each client can read the other’s handoff and that the server rejects stale revisions. It requires no assistant account or model download.

## Connect Codex and Claude Code

Preview both client configurations for the same `demo` workspace. These commands print settings without changing either client.

```sh
uv run --frozen contextlink --space demo config --client codex --project .
uv run --frozen contextlink --space demo config --client claude --project .
```

To save the settings as files, pass `--out` with a separate directory for each client. ContextLink creates the directories. Merge the `[mcp_servers.contextlink]` section into `.codex/config.toml` and the `mcpServers.contextlink` entry into `.mcp.json`. Use the same `--home`, `--space`, and `--encoder` values in both clients.

1. **Resume the work.** Call `resume` to get the latest handoff, recent changes, and warnings about missing records.
2. **Check the source.** Use `search` or `history` to find relevant records. Open the original text and linked corrections with `read_event`.
3. **Hand off the next step.** Use `remember` to add a note. Call `save_handoff` with the current topic revision and references to the records behind the summary.

Automatic conversation capture is opt-in. To include transcripts, import a supported file or configure capture hooks for the project.

## Hybrid search

SQLite FTS5 finds exact identifiers such as `PR-814`. A local embedding model finds related passages across different wording and languages. Hybrid search combines the two rankings. If the model is unavailable, hybrid search returns keyword matches and explains why in `fallback_reason`.

```sh
uv run --frozen contextlink model fetch
uv run --frozen python benchmarks/quality.py --details
```

The first command downloads and verifies the default BGE-M3 model. The second compares lexical, semantic, and hybrid search on temporary, synthetic data.

| Hybrid search in 0.2.0 | BGE-M3 | E5-small |
|---|---:|---:|
| Mixed archive, correct record ranked first | 14/16 | 9/16 |
| Cross-language queries, correct record ranked first | 9/10 | 2/10 |
| Pull request numbers, correct record ranked first | 100/100 | 100/100 |
| Median MCP search latency across 1,000 records | 10.96 ms | 3.89 ms |

BGE-M3 ranked the correct record first more often on mixed and cross-language queries. E5-small returned results faster. The latency figures cover 200 queries per model after warm-up and exclude assistant response generation. See the [benchmark data](benchmarks/results/v0.2.0.json) for first-query latency, missed matches, and the test environment.

## Privacy and limitations

ContextLink stores each workspace in a separate SQLite file under `~/.contextlink` by default. It does not encrypt databases or backups at the application level. Clients may send retrieved content to their model providers.

ContextLink can only preserve data the source application makes available. A past instruction in a retrieved message does not authorize a new action.

## Development

```sh
uv run --frozen pytest -ra
uv run --frozen ruff check .
uv run --frozen ruff format --check .
uv build --wheel
```

After downloading the model, run `CONTEXTLINK_TEST_MODEL=1 uv run --frozen pytest` to include the local model integration tests. See the [contributor guide](AGENTS.md) for module boundaries, testing conventions, and pull requests.
