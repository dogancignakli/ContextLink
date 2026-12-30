# Setup and operations

**English** · [Türkçe](kurulum.md) · [ContextLink](../README.md)

## Prerequisites

Use [uv](https://docs.astral.sh/uv/), preferably with Python 3.14. Python 3.12 and 3.13 support plain JSONL. Importing compressed `.jsonl.zst` files requires Python 3.14 or later. SQLite must have FTS5 enabled. Run the commands below from the repository root in Bash or Zsh.

```sh
uv sync --frozen
uv run --frozen contextlink --help
uv run --frozen pytest tests/test_mcp.py::test_two_way_handoff
```

The last command starts two independent MCP server processes against a temporary database. It tests handoffs in both directions and checks that the server rejects a stale revision. You can run it without model weights, an assistant account, or client configuration.

## Local configuration

| Option | Environment variable | Default or scope |
|---|---|---|
| `--home` | `CONTEXTLINK_HOME` | Each workspace has a database under `~/.contextlink` by default. |
| `--space` | — | Required for every command except `model`. |
| `--encoder` | `CONTEXTLINK_ENCODER` | Defaults to `bge-m3`. Use `e5-small` to reduce memory use. |
| `--model-dir` | `CONTEXTLINK_MODEL_DIR` | Defaults to a directory under `~/.cache/contextlink/` for the selected model and revision. |
| `--client` | — | Identifies the source of MCP writes. Use `codex` or `claude` for configuration and imports. |

Use the same `--home`, `--space`, and `--encoder` for clients sharing a project. A workspace name must be 1–63 characters long. Start with a lowercase ASCII letter or digit. The remaining characters can also include hyphens and underscores. Each workspace uses one file named `<space>.sqlite3`. Keep the live database on a local disk, away from network drives and cloud sync folders.

## Prepare the search model

```sh
uv run --frozen contextlink model status
uv run --frozen contextlink model fetch
```

`model fetch` downloads a pinned revision from Hugging Face. It checks the size and SHA-256 digest of both the tokenizer and the ONNX model. If an existing file fails verification, the command leaves it untouched. Inspect the path in `model status` and select an empty `--model-dir` if necessary.

Search never starts a download. If the model is missing, the default hybrid search returns keyword results and explains the fallback in `fallback_reason`. A request for semantic search alone returns an error.

## Generate client settings

Set `PROJECT` to the root of the project that will use ContextLink. This example uses the current directory. `config` writes settings to a staging directory and leaves the clients’ existing settings intact. Each `--out` path must be new.

```sh
PROJECT="$PWD"
STAGE="$(mktemp -d)"
uv run --frozen contextlink --space demo config --client codex --project "$PROJECT" --out "$STAGE/codex"
uv run --frozen contextlink --space demo config --client claude --project "$PROJECT" --out "$STAGE/claude"
cat "$STAGE/codex/.codex/config.toml"
cat "$STAGE/claude/.mcp.json"
```

| Client | Section to merge | Connection check |
|---|---|---|
| [Codex](https://learn.chatgpt.com/docs/extend/mcp?surface=cli) | `[mcp_servers.contextlink]` in `.codex/config.toml` | `codex mcp get contextlink` |
| [Claude Code](https://code.claude.com/docs/en/mcp) | `mcpServers.contextlink` in `.mcp.json` | `claude mcp get contextlink` |

Merge only the indicated section into the target project. The generated commands contain absolute paths to the Python executable and data directory. Regenerate them if you move the virtual environment. Run the connection check from the target project, complete the client’s trust and permission prompts, and verify that `resume` works in a new session.

For reviewers, append `--read-only` to the server command. This removes `remember` and `save_handoff` from the tool list. Separately installed capture hooks continue to run.

## Save notes and handoffs on request

By default, the server instructs the assistant to save a handoff after meaningful progress. To choose when to save, generate settings for **both** clients with `--manual-save`.

```sh
uv run --frozen contextlink --space demo config --client codex --project . --manual-save
uv run --frozen contextlink --space demo config --client claude --project . --manual-save
```

Without `--out`, these commands print the settings as JSON. For an existing connection, append `"--manual-save"` to the ContextLink server’s `args` array in each client that needs to save notes. You can also pass the flag directly to `serve`. The server rejects `--manual-save` combined with `--read-only`.

Call `resume` in a new session on both clients and check that they report the same workspace. An empty workspace returns `head=0` and `handoff=null`.

| What to ask | Expected action |
|---|---|
| “Save a note in ContextLink that we’re waiting for approval to publish the report.” | `remember` records the note. |
| “Let’s stop here. Save a handoff in ContextLink.” | The assistant checks the revision with `resume` and uses `save_handoff` to record the goal, progress, open questions, and next step. |
| “Resume from ContextLink and summarize the latest decision and the open question.” | The second client calls `resume` and checks the source records with `read_event` as needed. |
| “Search ContextLink for approval to publish the report.” | `search` finds relevant records. Finding a note does not grant approval. |

`--manual-save` changes the MCP instructions and the descriptions of both write tools. The tools remain callable. If you need human approval for every write, configure the client to ask before running either tool. `config` rejects `--manual-save` together with `--capture`. Remove any previously installed capture hooks separately.

## Optional transcript capture

Connecting over MCP does not automatically archive conversations. When enabled, capture can include earlier lines from the current session. Check its scope in a project without sensitive data first.

Reuse `PROJECT` and `STAGE` from [Generate client settings](#generate-client-settings).

```sh
uv run --frozen contextlink --space demo config --client codex --project "$PROJECT" --capture --out "$STAGE/codex-capture"
uv run --frozen contextlink --space demo config --client claude --project "$PROJECT" --capture --out "$STAGE/claude-capture"
```

1. Review `.codex/hooks.json` for [Codex hooks](https://learn.chatgpt.com/docs/hooks) and `.claude/settings.local.json` for [Claude Code hooks](https://code.claude.com/docs/en/hooks). Add each ContextLink command to the existing hook lists once.
2. The templates handle `SessionStart`, `UserPromptSubmit`, `Stop`, `Interrupt`, and `SessionEnd`. Capture depends on the client providing the relevant event and local transcript.
3. On `SessionStart` and `UserPromptSubmit`, the client receives the workspace name, latest event ID, and warning count. Send a sample message, then use `resume` and `read_event` to verify the stored content and its source.
4. To stop automatic capture, remove only the ContextLink hook entries. Existing archives and backups remain available.

Codex transcripts live under `$CODEX_HOME/sessions` and Claude Code transcripts under `$CLAUDE_CONFIG_DIR/projects`. The default base directories are `~/.codex` and `~/.claude`, respectively. When a transcript is unavailable, a prompt or final reply may appear as an unverified `prompt_snapshot` or `stop_snapshot`.

### Sensitive data

`--include-tools` also stores tool inputs and outputs. These can contain credentials or customer data. ContextLink does not automatically anonymize messages or attachments. Keep the same capture policy throughout a session.

## Import and audit transcripts

Replace the example paths below with the files you intend to archive. `import` reads only the selected file. Use the same client, session ID, and tool capture policy when retrying an import.

```sh
uv run --frozen contextlink --space demo import --client codex --session session-1 /path/to/rollout.jsonl
uv run --frozen contextlink --space demo import --client claude --session session-2 /path/to/session.jsonl
uv run --frozen contextlink --space demo audit --client codex --session session-1 /path/to/rollout.jsonl
uv run --frozen contextlink --space demo audit --client claude --session session-2 /path/to/session.jsonl
uv run --frozen contextlink --space demo attach --key attachment-1 /path/to/report.pdf
```

`audit` reads the source again using the stored import settings. It checks supported content, ordering, attachments, and metadata. It reports the line number of the first mismatched record. If the file was truncated or rewritten, preserve the original import and use a new session ID.

Attachments can be up to 32 MiB each. `view_image` displays PNG, JPEG, GIF, and WebP images up to 4 MiB. `read_attachment` pages through the file by byte offset. Decode each Base64 chunk separately and concatenate the bytes in order. ContextLink never follows external links automatically. If you receive the original file later, archive it with `attach` and link a correction to the corresponding `gap` record.

## Manage the index

These commands assume the `demo` workspace already exists.

```sh
uv run --frozen contextlink --space demo index --status
uv run --frozen contextlink --space demo index
uv run --frozen contextlink --space demo search "Access to the reporting service" --limit 3 --explain
uv run --frozen contextlink --space demo search "PR-814" --mode lexical
```

Run `index` after a large import. It skips completed batches. `pending_events` counts records waiting for indexing. `rebuild_required` indicates that the stored model or passage splitting version differs from the selected configuration.

Each workspace stores vectors for one model. To switch to the smaller model, run the commands below. Also pass `--encoder e5-small` when generating settings for both clients. If you override `--model-dir`, give each model its own directory.

```sh
uv run --frozen contextlink --encoder e5-small model fetch
uv run --frozen contextlink --encoder e5-small --space demo index --rebuild
uv run --frozen contextlink --encoder e5-small --space demo index --status
```

`index --rebuild` replaces only the derived vectors. Messages, attachments, and event IDs remain intact. See the [architecture guide](architecture.md) for ranking and background indexing, and the [benchmark report](benchmarks.md) for the impact of model choice.

## Back up and restore a workspace

```sh
SNAPSHOT_DIR="$(mktemp -d)"
uv run --frozen contextlink --space demo verify --strict
uv run --frozen contextlink --space demo backup "$SNAPSHOT_DIR/demo.sqlite3"
uv run --frozen contextlink --space demo-restored restore "$SNAPSHOT_DIR/demo.sqlite3"
uv run --frozen contextlink --space demo-restored verify --strict
```

This example writes a snapshot to a temporary directory. The restored `demo-restored` workspace lives under the configured data directory. Choose a new workspace name for each restore. Keep long-term backups in a separate location with restricted access.

`backup` uses the [SQLite Online Backup API](https://www.sqlite.org/backup.html) to create a consistent snapshot and verify the source records in the copy. Copying only the main file of an open database can omit changes still in the write-ahead log.

`verify` checks SQLite integrity, event order, content hashes, full-text index entries, attachments, and existing vector blocks. With `--strict`, known gaps, skipped tool records, and capture errors also cause the check to fail. Verification cannot detect content the client never supplied.
