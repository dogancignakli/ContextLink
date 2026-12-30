"""Compare exact top-k and optional approximate search, independent of model speed."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter

import numpy as np

from contextlink.model import selected
from contextlink.store import Store, lexical_hits
from contextlink.vectors import Matrix, build

DIM = selected().dimensions
K = 64


def percentiles(values: list[float]) -> dict:
    p50, p95 = np.percentile(values, [50, 95])
    return {"p50_ms": round(float(p50), 3), "p95_ms": round(float(p95), 3)}


def measure(count, operation):
    samples = []
    results = []
    operation(0)
    for i in range(count):
        start = perf_counter()
        value = operation(i)
        samples.append(1e3 * (perf_counter() - start))
        results.append(value)
    return percentiles(samples), results


def unit(data):
    return data / np.linalg.norm(data, axis=1, keepdims=True)


def inputs(n, count):
    # One synthetic passage per record. Queries are independent members of the same clusters.
    rng = np.random.default_rng(17)
    centers = unit(rng.standard_normal((128, DIM), dtype=np.float32))

    def sample(rows):
        groups = rng.integers(len(centers), size=rows)
        noise = unit(rng.standard_normal((rows, DIM), dtype=np.float32))
        return unit(centers[groups] + noise)

    return sample(n), sample(count)


class Synthetic:
    key = "synthetic-v1"
    dimensions = DIM

    def __init__(self, data):
        self.data = data

    def passages(self, text):
        from contextlink.encoder import Passage

        yield Passage(0, len(text), [int(text.split()[1])])

    def embed(self, passages):
        return self.data[[p.tokens[0] for p in passages]]


def benchmark(n: int, count: int, ann: bool):
    data, queries = inputs(n, count)
    result = {"vectors": n, "queries": count, "dimensions": DIM, "k": K}
    with TemporaryDirectory() as root:
        store = Store(Path(root), "synthetic")
        with store.transaction(write=True) as db:
            for i in range(n):
                store.append(
                    db,
                    key=str(i),
                    source="fixture",
                    session="s",
                    topic="main" if i % 5 else "other",
                    kind="progress",
                    content=f"PR {i} ödeme modülü güncellendi. Aynı açıklama",
                    details={},
                )
        encoder = Synthetic(data)
        build(store, encoder)
        result["db_mib"] = round(store.path.stat().st_size / 2**20, 2)
        matrix = Matrix(DIM)
        start = perf_counter()
        matrix.sync(store, encoder, read_only=True)
        result["matrix_load_ms"] = round((perf_counter() - start) * 1000, 2)
        assert np.array_equal(matrix.data[:n], data)
        result["exact"], top = measure(count, lambda i: matrix.nearest(queries[i], None, K))
        result["topic_exact"], _ = measure(count, lambda i: matrix.nearest(queries[i], "other", K))
        with store.transaction() as db:
            result["fts_id"], _ = measure(count, lambda i: lexical_hits(db, f'"pr {i}"', None, K))
            result["fts_common_topic"], _ = measure(
                min(15, count), lambda _: lexical_hits(db, '"odeme"', "main", K)
            )
        truth = np.array([[h.event_id - 1 for h in hits] for hits in top])
        for i in range(min(count, 5)):
            assert np.array_equal(truth[i], np.argsort(-(data @ queries[i]))[:K])
        if ann:
            import usearch
            from usearch.index import Index

            index = Index(ndim=DIM, metric="cos", dtype="f32", connectivity=16, expansion_add=128)
            start = perf_counter()
            index.add(np.arange(n, dtype=np.uint64), data, threads=4)
            result["usearch"] = usearch.__version__
            result["ann_build_s"] = round(perf_counter() - start, 3)
            for expansion in (64, 256):
                index.expansion_search = expansion
                times, found = measure(count, lambda i: index.search(queries[i], K, threads=1).keys)
                for k in (1, 10, K):
                    hits = sum(
                        len(set(a[:k]) & set(b[:k])) for a, b in zip(truth, found, strict=True)
                    )
                    times[f"recall@{k}"] = round(hits / (count * k), 4)
                result[f"ann_{expansion}"] = times
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sizes", nargs="+", type=int, default=[1_000, 10_000, 100_000])
    parser.add_argument("--queries", type=int, default=100)
    parser.add_argument("--ann", action="store_true", help="Additionally compare USearch HNSW")
    args = parser.parse_args()
    if args.queries < 1 or min(args.sizes) < K:
        parser.error(f"Use at least {K} vectors and a positive query count.")
    for size in args.sizes:
        print(json.dumps(benchmark(size, args.queries, args.ann)), flush=True)
