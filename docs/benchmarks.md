# Tests and benchmarks

**English** · [Türkçe](olcumler.md) · [ContextLink](../README.md)

**ContextLink 0.3.0 · December 31, 2026 (UTC)**

The default configuration combines BGE-M3, SQLite FTS5, and exact vector search with NumPy. In the mixed archive, hybrid search with BGE-M3 ranked the target record first for 14 of 16 queries. E5-small did so for 9 of 16 queries and returned results faster. Both hybrid configurations matched all 100 pull request numbers.

The [recorded results](../benchmarks/results/v0.3.0.json) include test counts, model revisions, timings by stage, cases where BGE-M3 hybrid search missed the top spot, and SHA-256 digests of the benchmark inputs. The [architecture guide](architecture.md) explains how the results informed the design.

## Test coverage

| Python | Configuration | Passed | Skipped | Failed |
|---|---|---:|---:|---:|
| 3.14.7 | Model tests disabled | 92 | 5 | 0 |
| 3.14.7 | BGE-M3 | 97 | 0 | 0 |
| 3.14.7 | E5-small | 97 | 0 | 0 |
| 3.12.14 | Model tests disabled | 91 | 6 | 0 |
| 3.12.14 | BGE-M3 | 96 | 1 | 0 |
| 3.12.14 | E5-small | 96 | 1 | 0 |

Each row represents a run of the same suite on the date of the report. Current totals may differ as tests are added. Five tests require verified model files. The Python 3.12 run skipped the compressed transcript test because its standard library lacks `compression.zstd`.

- [MCP tests](../tests/test_mcp.py) exercise bidirectional handoffs across processes, stale revision rejection, read-only access, attachments, and workspace isolation.
- [Storage tests](../tests/test_store.py) and [capture tests](../tests/test_capture.py) cover duplicate writes, recovery after interruptions, and data integrity.
- [Search](../tests/test_search.py), [vector](../tests/test_vectors.py), and [local model](../tests/test_local_model.py) tests cover ranking, index updates, and retrieval from the last passage of a long message.

The MCP tests used local SDK clients. They did not use live assistant accounts, evaluate how accurately an assistant interpreted a handoff, or time response generation.

In a separate CLI check, Codex CLI 0.180.0 and Claude Code 2.1.358 each wrote a 13-line transcript with isolated profiles and fixed responses from a loopback server. Import and audit matched one synthetic prompt and one reply per client, with no gaps. The [fixture tests](../tests/test_client_shapes.py) use reduced envelopes. Other releases and tool formats may differ.

[Revision tests](../tests/test_revisions.py) cover references across topics, joined correction chains and failed schema upgrades. [Operations tests](../tests/test_operations.py) exercise read-only media, simulated link failures and sanitized copies.

## Retrieval quality

The [quality benchmark](../benchmarks/quality.py) assigns one target event ID to each query. Each cell reports two counts, **ranked first / ranked in the top three**. For example, `14 / 16` means the target ranked first 14 times and second or third twice.

| [Test cases](../benchmarks/cases.py) | Queries | Lexical | BGE-M3 semantic | BGE-M3 hybrid | E5-small hybrid |
|---|---:|---:|---:|---:|---:|
| 24 records with paraphrases and a correction | 16 | 6 / 6 | 15 / 16 | 16 / 16 | 13 / 15 |
| 8 pairs of opposing statements | 16 | 0 / 0 | 16 / 16 | 16 / 16 | 9 / 13 |
| Turkish and English queries across languages | 10 | 0 / 0 | 9 / 10 | 9 / 10 | 2 / 6 |
| 100 similar pull request numbers | 100 | 100 / 100 | 86 / 91 | 100 / 100 | 100 / 100 |
| Mixed archive with 156 records and 16 new questions | 16 | 0 / 0 | 13 / 16 | 14 / 16 | 9 / 13 |

Lexical search requires every term to match, which limited recall on paraphrased questions. Semantic search alone sometimes confused records with similar numeric identifiers. Giving identifier matches priority in hybrid search recovered all the PR numbers in this benchmark.

These datasets are small and synthetic. The mixed archive reuses records from the other groups, so the report keeps the groups separate. These measurements cannot establish performance on real conversations.

### Repeated identifiers and abbreviations

The [regression benchmark](../benchmarks/regressions.py) ran on this release and on commit `9280125`. The five original groups produced the same quality counts and the same recorded misses. In a separate sample with 100 distinct codes, both models put the right PR first for all four question templates.

With nine records per PR, all 400 questions still found the right code. The table counts how often the **change description** ranked above eight status notes, out of 100 per row. Values show the previous and current versions.

| Question about the PR | BGE-M3 | E5-small |
|---|---:|---:|
| Which operation was performed? | 0 → 30 | 0 → 53 |
| What changed? | 0 → 0 | 0 → 12 |
| Payment service change, Turkish | 0 → 100 | 99 → 100 |
| Payment service change, English | 0 → 100 | 0 → 100 |

Including the component helped distinguish the description from routine updates. For vague questions, compare multiple records with the same code.

When all 97 records contained `H1`, the target moved from rank 66 to 1 with BGE-M3 and 65 to 1 with E5-small. When only the target spelled out the phrase and lacked `H1`, it fell outside the BGE-M3 window and ranked 16th with E5-small. A workspace alias mapping `H1` to `Saatlik grafik` put it first with both. The alias was supplied by the experiment. ContextLink ships no subject-specific dictionary.

### When the first result was wrong

For each of the three queries below, BGE-M3 hybrid search ranked the target **second**. Record numbers refer to the order within each group.

| Query intent | First result | Expected record |
|---|---|---|
| Find how images were made available offline, asked in English | Resizing images (12) | Browser caching (11) |
| Find the decision restricting reporting to the internal network | Limits on sharing meeting decisions (55) | ADR-417 (8) |
| Find the new presentation time | A general meeting time change (56) | The corrected presentation time (20) |

In the last case, the correction ranked above the old presentation time (19). An unrelated meeting still came first. For decisions involving dates, permissions, or approvals, check the original message and its linked corrections before acting.

## Search latency

The benchmark ran on macOS arm64 with an Apple M3 Pro, 18 GB of memory, Python 3.14.7, SQLite 3.53.1, NumPy 2.6.0, and ONNX Runtime 1.32.0. Inference ran on the CPU. The [model definitions](../src/contextlink/model.py) pin the quantized ONNX files and tokenizer revisions.

The [latency benchmark](../benchmarks/latency.py) generated 1,000 records from 24 short text templates with unique document IDs. Each mode ran 200 sequential queries with five results per query and `explain=true`. The benchmark timed connection setup and the first query separately. Subsequent calls use the median (p50) and 95th percentile (p95). Timings exclude downloads.

| Operation | BGE-M3 | E5-small |
|---|---:|---:|
| Model and tokenizer size | 587 MB | 135 MB |
| Initial indexing, including model loading | 15.48 s | 2.16 s |
| MCP connection | 355.15 ms | 323.35 ms |
| First MCP search with an existing index | 1,132.78 ms | 420.88 ms |
| Subsequent hybrid MCP searches, p50 / p95 | 14.57 / 21.78 ms | 4.87 / 6.35 ms |
| In-process hybrid search, p50 / p95 | 10.43 / 16.56 ms | 3.18 / 4.30 ms |
| In-process semantic search, p50 / p95 | 10.03 / 16.56 ms | 3.00 / 4.54 ms |
| In-process lexical search, p50 / p95 | 0.60 / 0.88 ms | 0.62 / 0.94 ms |

For in-process hybrid search with BGE-M3, the median cost of embedding a query was 7.832 ms. Scanning the vectors took 0.184 ms. At this scale, query encoding offers the largest opportunity to reduce latency. A persistent MCP process keeps the model in memory. Each CLI invocation starts a new process.

### Memory and attachment reads

The [memory probe](../benchmarks/memory.py) sampled resident memory (MiB) in two MCP processes using one 12-event workspace. Each cell shows the two processes separately. Shared pages can appear in both. Values depend on OS memory pressure.

| Model | After resume | After three searches each | After eight idle seconds |
|---|---:|---:|---:|
| BGE-M3 | 80 / 79 | 883 / 1,564 | 438 / 454 |
| E5-small | 79 / 79 | 764 / 763 | 466 / 448 |

This test used `--model-idle-seconds 6`. The next search reloaded just the requesting process. The default keeps the model loaded to avoid repeat startup costs.

The [attachment benchmark](../benchmarks/attachments.py) read and verified a 32 MiB file. With 24,000-byte chunks, 1,399 calls took 33.20 s on `9280125` and 5.35 s in 0.3.0. Using the new 256 KiB limit took 128 calls and 0.53 s. These local timings include Base64 conversion and exclude MCP transport.

## Vector search at scale

The [scaling benchmark](../benchmarks/scale.py) isolates search from model inference by generating synthetic 1,024-dimensional unit vectors from 128 clusters with random seed 17. At each size, it retrieves the nearest 64 candidates for 100 queries. FTS5 measurements include identifier lookups and 15 repetitions of a common word search with a topic filter.

| Vectors | Matrix load | Exact scan p50 / p95 | FTS5 identifier p50 | FTS5 common word p50 |
|---|---:|---:|---:|---:|
| 1,000 | 3.49 ms | 0.101 / 0.114 ms | 0.050 ms | 1.379 ms |
| 10,000 | 31.61 ms | 0.627 / 0.725 ms | 0.037 ms | 5.414 ms |
| 100,000 | 359.92 ms | 5.652 / 6.278 ms | 0.047 ms | 42.825 ms |

At 100,000 vectors, the raw matrix alone needs about 391 MiB per process (`100000 × 1024 × 4` bytes). The model, row metadata, and spare capacity require additional memory. Common words can also be expensive because FTS5 has to rank many matches.

### Approximate search

Building a 100,000-vector HNSW index with [USearch](https://github.com/unum-cloud/usearch) 2.26.6 took 31.18 seconds. The benchmark used the same queries for approximate and exact search. `Recall@64` is the average fraction of the exact search’s top 64 candidates that approximate search recovered. It does not measure whether an assistant answered the question correctly.

| Method | Median | p95 | Recall@64 |
|---|---:|---:|---:|
| Exact NumPy scan, reference | 5.652 ms | 6.278 ms | 100% |
| USearch, `expansion_search=64` | 0.601 ms | 0.839 ms | 94.42% |
| USearch, `expansion_search=256` | 0.901 ms | 1.214 ms | 99.92% |

ContextLink uses SQLite for transactional storage and full-text search on one machine. The USearch experiment compares vector search methods only. It does not rank database engines. Exact NumPy search avoids building and maintaining a second index. Revisit approximate search if scan time or memory use per process becomes a constraint on real archives.

## Reproduce the measurements

Run the following commands from the repository root in Bash or Zsh. Downloading model files requires network access. The benchmarks create temporary databases. Only the final command adds USearch to its environment.

```sh
uv sync --frozen
uv run --frozen pytest -ra
uv run --frozen ruff check .
uv run --frozen ruff format --check .
uv run --frozen ty check src
uv run --frozen python benchmarks/attachments.py
uv run --frozen python benchmarks/attachments.py --limit 262144

for encoder in bge-m3 e5-small; do
  (
    export CONTEXTLINK_ENCODER="$encoder"
    uv run --frozen contextlink model fetch
    CONTEXTLINK_TEST_MODEL=1 uv run --frozen pytest -ra
    uv run --frozen python benchmarks/quality.py --details
    uv run --frozen python benchmarks/regressions.py
    uv run --frozen python benchmarks/memory.py
    uv run --frozen python benchmarks/latency.py --records 1000 --queries 200 --mcp
  )
done

(
  export UV_PROJECT_ENVIRONMENT="$(mktemp -d)/.venv"
  uv run --frozen --python 3.12 pytest -ra
  for encoder in bge-m3 e5-small; do
    CONTEXTLINK_ENCODER="$encoder" CONTEXTLINK_TEST_MODEL=1 \
      uv run --frozen --python 3.12 pytest -ra
  done
)

CONTEXTLINK_ENCODER=bge-m3 uv run --frozen --with usearch==2.26.6 \
  python benchmarks/scale.py --ann
```

The scripts write JSON to standard output. The quality and scaling scripts emit one experiment per line. System load, caches, text length, and parallel indexing can affect timings and rankings. Record the hardware, dependency versions, and dataset changes when comparing runs.
