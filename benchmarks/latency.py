"""Time real local embeddings, storage, warm queries and optional MCP round trips."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from collections import defaultdict
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter

from cases import DOCUMENTS, QUERIES
from scale import percentiles

from contextlink.model import DEFAULT_ENCODER, model_dir
from contextlink.search import SearchEngine, elapsed
from contextlink.store import Store


def seed(store: Store, count: int):
    with store.transaction(write=True) as db:
        for i in range(count):
            text = f"DOC-{10000 + i} • {DOCUMENTS[i % len(DOCUMENTS)]}"
            store.append(
                db,
                source="fixture",
                session="s",
                key=str(i),
                topic="main",
                kind="observation",
                content=text,
                details={},
            )


def prompts(count: int, size: int):
    # Repeatable mixture of paraphrases, exact references and common words.
    for i in range(count):
        match i % 4:
            case 0:
                yield f"DOC-{10000 + (i * 17) % size}"
            case 1:
                yield "raporlama servisi"
            case _:
                yield QUERIES[6 + (i * 7 + i // 4) % 10][0]


async def mcp_round_trips(home: Path, questions: list[str]):
    from mcp import Client, StdioServerParameters

    server = StdioServerParameters(
        command=sys.executable,
        args=[
            "-I",
            "-m",
            "contextlink",
            "--home",
            str(home),
            "--space",
            "fixture",
            "--model-dir",
            str(model_dir().absolute()),
            "--encoder",
            os.getenv("CONTEXTLINK_ENCODER", DEFAULT_ENCODER),
            "serve",
            "--client",
            "timing",
        ],
    )
    samples = []
    start = perf_counter()
    async with Client(server, read_timeout_seconds=60) as client:
        connection = elapsed(start)
        for question in [questions[0], *questions]:
            start = perf_counter()
            reply = await client.call_tool(
                "search", {"query": question, "limit": 5, "explain": True}
            )
            samples.append(elapsed(start))
            assert not reply.is_error and reply.structured_content["mode"] == "hybrid"
    return {"connect_ms": connection, "first_search_ms": samples[0], **percentiles(samples[1:])}


def run(count, queries, mcp):
    result = {"records": count, "queries_per_mode": queries, "limit": 5}
    questions = list(prompts(queries, count))
    with TemporaryDirectory() as folder:
        home = Path(folder)
        store = Store(home, "fixture")
        seed(store, count)
        result["source_bytes"] = store.path.stat().st_size
        engine = SearchEngine(store)
        result["initial_index"] = engine.index()
        result["indexed_bytes"] = store.path.stat().st_size
        # Reload from the durable index without reusing the in-memory matrix.
        engine = SearchEngine(store)
        cold = engine.search(questions[0], explain=True, limit=5)
        assert cold["mode"] == "hybrid", cold.get("fallback_reason")
        result["first_search_ms"] = cold["timing_ms"]
        for mode in ("lexical", "semantic", "hybrid"):
            samples = defaultdict(list)
            for q in questions:
                response = engine.search(q, mode=mode, limit=5, explain=True)
                assert mode == response["mode"]
                for label, value in response["timing_ms"].items():
                    samples[label].append(value)
            result[mode] = {label: percentiles(values) for label, values in samples.items()}
        if mcp:
            result["mcp_hybrid"] = asyncio.run(mcp_round_trips(home, questions))
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--records", type=int, default=1000)
    parser.add_argument("--queries", type=int, default=100)
    parser.add_argument("--mcp", action="store_true")
    args = parser.parse_args()
    if min(args.records, args.queries) < 1:
        parser.error("Use positive counts.")
    run(args.records, args.queries, args.mcp)
