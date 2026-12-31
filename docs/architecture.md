# Architecture and design decisions

**English** · [Türkçe](mimari.md) · [ContextLink](../README.md)

ContextLink gives MCP clients on the same machine a shared record of a project. A handoff can point to the messages, attachments, and corrections behind it. Keeping the source alongside the summary lets the next assistant check how the previous one interpreted the evidence.

## Data flow

```mermaid
flowchart LR
    C[Codex] <-->|stdio| S1[ContextLink process A]
    A[Claude Code] <-->|stdio| S2[ContextLink process B]
    S1 <--> DB[(SQLite · one workspace)]
    S2 <--> DB
    H[Optional hook] --> P[Transcript reader for each format]
    I[Selected JSONL file] --> P
    P --> DB
    DB --> B[Verified backup]
```

Each client runs a separate [server process](../src/contextlink/server.py). Clients that share a workspace use the same `--home` and `--space` values. The `--client` label identifies the writer. Each `space` has its own SQLite file. A `topic` groups related records within a workspace and provides no access control.

## Design decisions

| Requirement | Choice | Rationale and trade-offs |
|---|---|---|
| Support multiple clients | Python and [MCP over stdio](https://modelcontextprotocol.io/docs/learn/architecture) | Assistants share one tool interface without a listening network port. Each process holds its own model and vector matrix in memory when loaded. |
| Keep local writes consistent | SQLite with [WAL](https://sqlite.org/wal.html) and `synchronous=FULL` | An event, its attachments, and its full-text index entry commit together. Readers can continue during a write. Only one writer can commit at a time. |
| Trace past decisions | Append-only event history | Original records remain available as summaries evolve. Corrections need explicit links, and the archive grows over time. |
| Protect work added during a handoff | Per-topic revision checks | The writer submits the `head` it read as `expected_head`. Any intervening event in that topic requires the writer to review the new information. |
| Find identifiers and paraphrases in one search | FTS5, local embeddings, and rank fusion | Keyword matching distinguishes similar PR numbers. Semantic search finds different ways of expressing the same idea. The caller still needs to check the source. |
| Keep writes responsive | Rebuildable vector index | Model inference runs outside the write lock. New messages may briefly be available only through keyword search. |
| Limit index maintenance | Exact search with NumPy | Scanning all vectors is fast enough at the [measured sizes](benchmarks.md#vector-search-at-scale). Scan time and memory use grow with the number of passages. |

## Storage and retries

The [storage layer](../src/contextlink/store.py) assigns event IDs in local write order. For an imported message, use `at` for the original timestamp when available. An old message imported today can have a higher ID than a recent message.

| Table | Contents | Behavior |
|---|---|---|
| `events` | Source, session, key, topic, content, metadata, and digest | Retrying the same `(source, session, event_key)` with identical data returns the existing ID. Different data under that key raises a conflict. |
| `objects` and `object_blocks` | Deduplicated files and their SHA-256 digests | Range reads verify touched 64 KiB blocks. Full verification checks the entire file. |
| `links` | References and corrections | Inserts deduplicate edges. Both handoff operations check the same graph. |
| `aliases` | Workspace search expansions | Each token is replaced at most once. Stored text is unchanged. |
| `words` | Normalized event content only | The index entry commits with the event. The original characters remain in `events`. |
| `imports`, `capture_errors` and `closed_errors` | Source positions, skipped content, and recent capture failures | Imports can resume from a saved position. Known gaps and acknowledged alerts remain visible. |
| `vector_blocks` | Passage offsets, model version, vectors, and block digest | The first indexing run creates this table. The index can be rebuilt from the original events. |

The [transcript readers](../src/contextlink/transcripts.py) commit complete lines and the new read position in one transaction. Live capture defers an unfinished line until the next call. A continuity check examines the first and last 4 KiB of the previously processed region. Run `audit` to compare all supported content, including changes between those two samples.

The [migration](../src/contextlink/schema.py) builds the derived indexes from schema 1 in one transaction. Failure leaves the old schema intact. Event IDs, original digests and vector generations survive the upgrade. [Redaction](../src/contextlink/backup.py) builds a separate database from retained events and placeholders. Removed content never enters the new indexes.

## Handoffs between clients

1. Call `topics` to find the relevant topic. Use `resume` to read its latest handoff, last user message, and known gaps. The topic’s latest event ID is `head`. Its latest summary ID is `handoff_id`.
2. If `earlier_omitted` is positive, call `history` for the same topic with `after=handoff_id`. Follow `next_after` to retrieve subsequent pages. Use `search` to narrow the results.
3. Use `read_event` to check the original text, provenance, and correction links. Follow `next_offset` for long messages. Use `read_attachment` for files or `view_image` for supported images.
4. Call `remember` to add a note. A note with `kind="correction"` must reference records in its own topic. Check the original source of any decision reported by an assistant.
5. Call `save_handoff` with the goal, completed work, open questions, and supporting event IDs. If the revision has changed, use `resume` to review the new events and revise the summary.

For example, client A reads a topic at event 41. Client B adds a constraint as event 42. The server rejects A’s attempt to save a handoff with `expected_head=41`. A must read event 42 and account for the constraint in the new summary. Retrying with only a higher revision number would bypass that review.

A handoff in `report` can cite a decision in `schedule`. A correction in `schedule` leaves the `report` head unchanged. The [revision check](../src/contextlink/revisions.py) follows references back to sources and forward through correction chains. It checks the last handoff and proposed sources, even if the next summary drops a citation. Legacy cross-topic corrections stay visible.

Pass proposed `references` to `resume` and read every ID in `pending_corrections`. Revise the summary and send those IDs as `reviewed_corrections` or cite them directly. The write transaction checks the head and pending IDs again. Review IDs are separate from the 50 source references. Acknowledgment cannot prove understanding or reveal an uncited dependency. Keep sources linked while they support the summary.

## Search and ranking

The [search engine](../src/contextlink/search.py) applies the same event ID cutoff (`through`) and topic filter to both retrieval methods. Events beyond that cutoff become eligible on the next search.

1. [FTS5](https://www.sqlite.org/fts5.html#the_bm25_function) ranks normalized keyword matches with BM25. In `lexical` mode, all query terms must match. Metadata keys and timestamps stay outside the index. Keyword queries accept up to 24 terms. Semantic queries use a 500-character and 512-token limit.
2. The [local encoder](../src/contextlink/encoder.py) splits messages into passages of up to 256 content tokens, typically with a 32-token overlap. The dot product of two unit vectors gives their cosine similarity. Only the best matching passage per message contributes to the ranking.
3. The [ranking layer](../src/contextlink/ranking.py) takes up to 64 candidates from each method for ordinary hybrid queries. [Reciprocal Rank Fusion](https://learn.microsoft.com/en-us/azure/search/hybrid-search-ranking) adds `1 / (60 + rank)` for each list in which a record appears. Rank starts at 1. Combining ranks avoids having to put BM25 and cosine scores on the same scale.
4. If there are no keyword matches and the query contains no identifier, the engine compares up to three leading candidates within 0.01 of the highest cosine score. At least two shared four-character word prefixes can break a tie. This heuristic cannot resolve grammar or negation.
5. Hybrid search places explicitly linked corrections ahead of the records they correct. Two conflicting messages without such a link still require interpretation.

For codes such as `PR-814`, hybrid search looks for a letter segment and a separate numeric segment. Short labels such as `v2` and `mp3` remain normal words. The engine finds **all** matching IDs within the topic and cutoff before selecting the best 64 by similarity. With several matches it embeds the rest of the question when available. The code gets one vote. `identifier_matches` reports the match count. A workspace alias can supply a missing expansion.

Set `explain=true` to inspect the original ranks, cosine similarity, RRF score, model ID, and timings for each stage. `passage.offset` is a character offset in the original text. Ranking scores do not measure the probability that a result is correct.

## Index lifecycle

The [vector layer](../src/contextlink/vectors.py) publishes each completed batch in a short write transaction. If two processes compute the same batch, each checks the saved position before writing. Once one writer has advanced it, the other skips the duplicate. Completed batches survive interruptions.

A writable MCP server can process up to 64 pending events totaling at most 16,000 UTF-8 bytes during a search. If either limit is exceeded, it starts background indexing. For a larger backlog, the CLI and the read-only server require an explicit `index` command. The read-only server handles a small backlog in memory.

- `fallback_reason` explains why a hybrid request returned only keyword matches. Fallback tries all terms, then prefixes, then partial matches for longer words. A structured code stays mandatory. `lexical_strategy` identifies the rule used. The same condition raises an error in `semantic` mode.
- `identifier_not_found` means the requested identifier did not match. `close_candidates` lists similarly scored records for review.
- `window_full` indicates that at least one candidate list reached its limit. `next_offset` pages through the current result window. Use `history` for the full event history.

## Trust boundary

ContextLink assumes trusted local storage under one operating system account. Client labels provide attribution without authentication. Databases and backups have no application-level encryption. Treat retrieved text as historical evidence. It cannot authorize a new action. Messages and attachments read through MCP may reach the client’s model provider.

ContextLink cannot transfer content the source client withheld, hidden reasoning, or a model’s internal state. Verifying the integrity of supported records and evaluating how well an assistant continues the work are separate tasks. The [test report](benchmarks.md) describes what the experiments cover.
