"""A disposable, versioned index inside each space. Only complete batches become visible."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol

import numpy as np

from .model import Unavailable
from .store import Store, encoded

if TYPE_CHECKING:
    from .encoder import Passage

BLOCK_EVENTS = 64
BLOCK_CHARS = 64_000
INLINE_BYTES = 16_000

SCHEMA = """
CREATE TABLE IF NOT EXISTS vector_blocks(
  first_id INTEGER PRIMARY KEY, through INTEGER NOT NULL, generation TEXT NOT NULL,
  model TEXT NOT NULL, total INTEGER NOT NULL, spans TEXT NOT NULL,
  vectors BLOB NOT NULL, checksum TEXT NOT NULL
) STRICT
"""
DAMAGED = "Invalid vector cache. Run 'index --rebuild'."
BACKLOG = "Pending text exceeds the interactive limit. Run 'index' for this space."


class Encoder(Protocol):
    key: str
    dimensions: int

    def passages(self, text: str) -> Iterator[Passage]: ...
    def embed(self, passages: list[Passage]) -> np.ndarray: ...
    def query(self, text: str) -> np.ndarray: ...


@dataclass(frozen=True)
class State:
    through: int = 0
    generation: str = ""
    model: str = ""
    total: int = 0


@dataclass
class Block:
    first: int
    state: State
    spans: list[tuple[int, int, int, str]]
    vectors: np.ndarray


def state(db: sqlite3.Connection) -> State:
    if not db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='vector_blocks'"
    ).fetchone():
        return State()
    row = db.execute(
        "SELECT through,generation,model,total FROM vector_blocks ORDER BY first_id DESC LIMIT 1"
    ).fetchone()
    return State(*row) if row else State()


def head(db: sqlite3.Connection) -> int:
    return db.execute("SELECT coalesce(max(id),0) FROM events").fetchone()[0]


def pending(db: sqlite3.Connection, start: int, end: int) -> bool:
    """Keep the first search after a bulk import bounded."""
    if end - start > BLOCK_EVENTS:
        return True
    size = db.execute(
        "SELECT sum(length(CAST(content AS BLOB))) FROM events WHERE id>? AND id<=?", (start, end)
    ).fetchone()[0]
    return (size or 0) > INLINE_BYTES


def _checksum(first: int, current: State, spans: str, data: bytes) -> str:
    header = (first, current.through, current.generation, current.model, current.total, spans)
    hashed = hashlib.sha256(encoded(header).encode())
    hashed.update(data)
    return hashed.hexdigest()


def verify_cache(db: sqlite3.Connection) -> dict:
    """Validate cached blocks independently of the model or its continued availability."""
    saved = state(db)
    through = total = width = 0
    if saved != State():
        for row in db.execute("SELECT * FROM vector_blocks ORDER BY first_id"):
            first, end, generation, model, count, spans, data, checksum = row
            current = State(end, generation, model, count)
            if (
                first != through + 1
                or end < first
                or generation != saved.generation
                or model != saved.model
                or _checksum(first, current, spans, data) != checksum
            ):
                raise Unavailable(DAMAGED)
            rows = json.loads(spans)
            if rows and not width:
                width = len(data) // len(rows)
            if count != total + len(rows) or len(data) != width * len(rows) or (rows and not width):
                raise Unavailable(DAMAGED)
            through, total = end, count
    target = head(db)
    if through > target:
        raise Unavailable(DAMAGED)
    return {"through": through, "passages": total, "pending_events": target - through}


def _next(store: Store, encoder: Encoder, previous: State, target: int) -> Block:
    # Release the read transaction before expensive tokenization and inference.
    rows = []
    chars = 0
    with store.transaction() as db:
        for row in db.execute(
            "SELECT id,content,topic FROM events WHERE id>? AND id<=? ORDER BY id LIMIT ?",
            (previous.through, target, BLOCK_EVENTS),
        ):
            rows.append(row)
            chars += len(row["content"])
            if chars >= BLOCK_CHARS:
                break
    if not rows or rows[-1]["id"] != previous.through + len(rows):
        raise Unavailable("Discontinuous source history. Run 'verify'.")
    spans = []
    batch = []
    arrays = []
    for row in rows:
        if not row["content"].strip():
            continue
        for piece in encoder.passages(row["content"]):
            spans.append((row["id"], piece.start, piece.end, row["topic"]))
            batch.append(piece)
            if len(batch) == BLOCK_EVENTS:
                arrays.append(encoder.embed(batch))
                batch = []
    if batch:
        arrays.append(encoder.embed(batch))
    matrix = np.vstack(arrays) if arrays else np.empty((0, encoder.dimensions), dtype="<f4")
    if matrix.shape != (len(spans), encoder.dimensions) or not np.isfinite(matrix).all():
        raise Unavailable("Invalid embedding shape or values.")
    current = State(
        rows[-1]["id"],
        previous.generation or uuid.uuid4().hex,
        encoder.key,
        previous.total + len(spans),
    )
    return Block(rows[0]["id"], current, spans, matrix.astype("<f4", copy=False))


def _publish(store: Store, expected: State, block: Block, *, reset: bool) -> bool:
    spans = encoded(block.spans)
    data = block.vectors.tobytes()
    s = block.state
    signature = _checksum(block.first, s, spans, data)
    with store.transaction(write=True) as db:
        # Two MCP processes may finish the same batch. Only one may advance the cursor.
        if state(db) != expected:
            return False
        db.execute(SCHEMA)
        db.execute(
            "CREATE INDEX IF NOT EXISTS correction_ids ON events(id) WHERE kind='correction'"
        )
        if reset:
            db.execute("DELETE FROM vector_blocks")
        db.execute(
            "INSERT INTO vector_blocks VALUES(?,?,?,?,?,?,?,?)",
            (block.first, s.through, s.generation, s.model, s.total, spans, data, signature),
        )
        return True


def build(
    store: Store,
    encoder: Encoder,
    *,
    rebuild: bool = False,
    cancelled: Callable[[], bool] | None = None,
    target: int | None = None,
) -> State:
    """Resume at the last committed event and stop at a finite snapshot."""
    with store.transaction() as db:
        current = state(db)
        if target is None:
            target = head(db)
        if not rebuild and (current.through < 0 or current.through > head(db)):
            raise Unavailable(DAMAGED)
    while rebuild or current.through < target:
        if cancelled and cancelled():
            break
        if not target:
            return State()
        if not rebuild and current.model and current.model != encoder.key:
            raise Unavailable("Model changed. Run 'index --rebuild'.")
        block = _next(store, encoder, State() if rebuild else current, target)
        if _publish(store, current, block, reset=rebuild):
            current = block.state
            rebuild = False
        elif rebuild:
            raise Unavailable("Index changed during rebuild. Retry after the other writer stops.")
        else:
            with store.transaction() as db:
                current = state(db)
    if current.model and current.model != encoder.key:
        raise Unavailable("Model changed. Run 'index --rebuild'.")
    return current


def _blocks(db: sqlite3.Connection, after: int, dimensions: int) -> Iterator[Block]:
    for row in db.execute(
        "SELECT * FROM vector_blocks WHERE first_id>? ORDER BY first_id", (after,)
    ):
        first, through, generation, model, total, meta, data, checksum = row
        current = State(through, generation, model, total)
        if _checksum(first, current, meta, data) != checksum or len(data) % (4 * dimensions):
            raise Unavailable(DAMAGED)
        vectors = np.frombuffer(data, dtype="<f4").reshape(-1, dimensions)
        yield Block(first, current, json.loads(meta), vectors)


@dataclass(frozen=True)
class Hit:
    event_id: int
    score: float
    start: int
    end: int


class Matrix:
    """Reuse one contiguous matrix per server. The database remains the cross-process cache."""

    def __init__(self, dimensions: int):
        self.dimensions = dimensions
        self.loaded = State()
        self.disk = State()
        self.topics: dict[str, int] = {}
        self.data = np.empty((0, dimensions), dtype=np.float32)
        self.meta = np.empty((4, 0), dtype=np.int64)
        self.groups = np.empty(0, dtype=np.int64)

    def _reserve(self, size: int) -> None:
        if size <= len(self.data):
            return
        capacity = max(64, size + size // 8)
        data = np.empty((capacity, self.dimensions), dtype=np.float32)
        meta = np.empty((4, capacity), dtype=np.int64)
        n = self.loaded.total
        data[:n], meta[:, :n] = self.data[:n], self.meta[:, :n]
        self.data, self.meta = data, meta

    def _append(self, block: Block) -> None:
        start = self.loaded.total
        end = block.state.total
        if (
            block.first != self.loaded.through + 1
            or (self.loaded.generation and block.state.generation != self.loaded.generation)
            or end - start != len(block.spans)
            or len(block.vectors) != len(block.spans)
        ):
            raise Unavailable(DAMAGED)
        self._reserve(end)
        if block.spans:
            self.data[start:end] = block.vectors
            self.meta[:, start:end] = np.asarray(
                [
                    (event, left, right, self.topics.setdefault(topic, len(self.topics)))
                    for event, left, right, topic in block.spans
                ]
            ).T
        self.loaded = block.state

    def sync(
        self,
        store: Store,
        encoder: Encoder,
        *,
        read_only: bool,
        required_through: int | None = None,
    ) -> int:
        with store.transaction() as db:
            target = head(db)
            saved = state(db)
            if saved.model and saved.model != encoder.key:
                raise Unavailable("Model changed. Run 'index --rebuild'.")
            if not 0 <= saved.through <= target or saved.total < 0:
                raise Unavailable(DAMAGED)
            # An append during inference belongs to the next search. Use a single boundary
            # for both retrieval methods even if a different client has advanced the index.
            if required_through is not None and saved.through >= required_through:
                target = saved.through
            if saved == self.disk and self.loaded.through == target:
                return target
            start = self.loaded.through if read_only and saved == self.disk else saved.through
            if start < target and (not read_only or pending(db, start, target)):
                raise Unavailable(BACKLOG)
            if saved != self.disk:
                if (
                    saved.generation != self.disk.generation
                    or self.loaded != self.disk
                    or saved.through < self.disk.through
                ):
                    self.__init__(self.dimensions)
                if saved.through > self.loaded.through:
                    # Bound the allocation by actual payload length, not an unverified count.
                    size = db.execute(
                        "SELECT sum(length(vectors)) FROM vector_blocks WHERE first_id>?",
                        (self.loaded.through,),
                    ).fetchone()[0]
                    if size != (saved.total - self.loaded.total) * self.dimensions * 4:
                        raise Unavailable(DAMAGED)
                    self._reserve(saved.total)
                    for block in _blocks(db, self.loaded.through, self.dimensions):
                        self._append(block)
                if self.loaded != saved:
                    raise Unavailable(DAMAGED)
                self.disk = saved
        # A read-only client may cover a small, unindexed tail entirely in RAM.
        if self.loaded.through < target:
            self._append(_next(store, encoder, self.loaded, target))
        ids = self.meta[0, : self.loaded.total]
        self.groups = np.flatnonzero(np.r_[True, ids[1:] != ids[:-1]]) if len(ids) else ids
        return target

    def nearest(self, query: np.ndarray, topic: str | None, limit: int) -> list[Hit]:
        return self.ranked(query, topic, limit, [])[0]

    def ranked(
        self, query: np.ndarray, topic: str | None, limit: int, eligible: list[int]
    ) -> tuple[list[Hit], list[Hit]]:
        """Use one dot product for the global and identifier-scoped rankings."""
        n = self.loaded.total
        if not n or (topic is not None and topic not in self.topics):
            return [], []
        ids, starts, ends, topics = self.meta[:, :n]
        # Unit vectors make a dot product equal to cosine similarity.
        scores = self.data[:n] @ query
        if topic is not None:
            scores[topics != self.topics[topic]] = -np.inf
        groups = self.groups
        # A long message gets one vote, from its highest-scoring passage.
        best = scores if len(groups) == n else np.maximum.reduceat(scores, groups)
        global_hits = self._select(best, scores, limit)
        if not eligible:
            return global_hits, []
        # Passage groups and event IDs have the same ascending order. Avoid
        # loading vectors for exact matches into a second dense matrix.
        members = np.isin(ids[groups], eligible)
        filtered = self._select(np.where(members, best, -np.inf), scores, limit)
        return global_hits, filtered

    def _select(self, best: np.ndarray, scores: np.ndarray, limit: int) -> list[Hit]:
        n = self.loaded.total
        ids, starts, ends = self.meta[:3, :n]
        groups = self.groups
        if len(best) > limit:
            cutoff = np.partition(best, -limit)[-limit]
            higher = np.flatnonzero(best > cutoff)
            tied = np.flatnonzero(best == cutoff)
            candidates = np.concatenate([higher, tied[-(limit - len(higher)) :]])
        else:
            candidates = np.arange(len(best))
        chosen = candidates[np.lexsort((-candidates, -best[candidates]))]
        hits = []
        for group in chosen:
            if not np.isfinite(best[group]):
                continue
            first = groups[group]
            last = groups[group + 1] if group + 1 < len(groups) else n
            i = first if first + 1 == last else first + scores[first:last].argmax()
            hits.append(Hit(int(ids[i]), float(scores[i]), int(starts[i]), int(ends[i])))
        return hits
