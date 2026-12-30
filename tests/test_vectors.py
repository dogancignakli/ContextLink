"""Exercise recovery, cross-client indexing and exact retrieval with no model downloads."""

import threading
from concurrent.futures import ThreadPoolExecutor

import numpy as np
import pytest

from contextlink.encoder import Passage
from contextlink.model import Unavailable
from contextlink.store import Store
from contextlink.vectors import Matrix, build, state


class Fake:
    dimensions = 3
    key = "stub-v1"

    def passages(self, text):
        start = 0
        for part in text.split("|"):
            yield Passage(start, start + len(part), [len(part) % 3])
            start += len(part) + 1

    def embed(self, passages):
        return np.eye(3, dtype=np.float32)[[p.tokens[0] for p in passages]]

    def query(self, text):
        return self.embed([next(self.passages(text))])[0]


def populate(store, size):
    with store.transaction(write=True) as db:
        for i in range(size):
            store.append(
                db,
                key=str(i),
                source="test",
                session="s",
                topic="main",
                kind="observation",
                content=f"sample {i}",
                details={},
            )


def test_two_servers_publish_each_batch_once_and_allow_writes_during_inference(tmp_path):
    store = Store(tmp_path, "shared")
    populate(store, 100)
    gate = threading.Barrier(2)

    class Racing(Fake):
        first = True

        def embed(self, passages):
            if self.first:
                self.first = False
                with store.transaction(write=True):
                    pass
                gate.wait(timeout=4)
            return super().embed(passages)

    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(lambda _: build(Store(tmp_path, "shared"), Racing()), range(2)))
    assert results[0] == results[1]
    assert results[0].through == results[0].total == 100
    matrix = Matrix(3)
    assert matrix.sync(store, Fake(), read_only=False) == 100
    assert store.verify()["verified_events"] == 100


def test_interrupted_build_resumes_and_rebuild_invalidates_old_matrices(tmp_path):
    store = Store(tmp_path, "shared")
    populate(store, 130)

    class FailOnce(Fake):
        calls = 0

        def embed(self, passages):
            self.calls += 1
            if self.calls == 2:
                raise Unavailable("inference interrupted")
            return super().embed(passages)

    encoder = FailOnce()
    with pytest.raises(Unavailable, match="interrupted"):
        build(store, encoder)
    with store.transaction() as db:
        assert state(db).through == 64
    assert build(store, encoder).through == 130
    assert encoder.calls == 4
    matrix = Matrix(3)
    matrix.sync(store, encoder, read_only=False)
    old = matrix.loaded.generation
    encoder.key = "new"
    with pytest.raises(Unavailable, match="changed"):
        build(store, encoder)
    new = build(store, encoder, rebuild=True)
    matrix.sync(store, encoder, read_only=False)
    assert old != new.generation == matrix.loaded.generation
    assert store.verify()["verified_events"] == 130


def test_damaged_cache_never_changes_source_and_can_be_rebuilt(tmp_path):
    store = Store(tmp_path, "lab")
    populate(store, 2)
    build(store, Fake())
    with store.transaction(write=True) as db:
        db.execute("UPDATE vector_blocks SET vectors=zeroblob(length(vectors))")
    with pytest.raises(Unavailable, match="rebuild"):
        Matrix(3).sync(store, Fake(), read_only=True)
    assert store.read(1)["text"] == "sample 0"
    build(store, Fake(), rebuild=True)
    assert Matrix(3).sync(store, Fake(), read_only=True) == 2


def test_best_passage_per_event_stable_ties_and_topic_filter(tmp_path):
    store = Store(tmp_path, "lab")
    for i, (topic, text) in enumerate(
        [("x", "a|bb|bb"), ("x", "ee"), ("x", "d"), ("y", "aa"), ("x", "   ")]
    ):
        with store.transaction(write=True) as db:
            store.append(
                db,
                key=str(i),
                source="demo",
                session="s",
                topic=topic,
                kind="user",
                content=text,
                details={},
            )
    enc = Fake()
    matrix = Matrix(3)
    assert matrix.sync(store, enc, read_only=True) == 5
    with store.transaction() as db:
        assert state(db).through == 0
    hits = matrix.nearest(enc.query("cc"), "x", 2)
    assert [h.event_id for h in hits] == [2, 1]
    assert (hits[1].start, hits[1].end) == (2, 4)
    assert not matrix.nearest(enc.query("cc"), "none", 10)
    assert [h.event_id for h in matrix.nearest(enc.query("cc"), None, 3)] == [4, 2, 1]
    build(store, enc)
    matrix.sync(store, enc, read_only=True)
    assert hits == matrix.nearest(enc.query("cc"), "x", 2)
