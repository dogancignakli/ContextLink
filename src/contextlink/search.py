"""Local search shared by the CLI and long-lived MCP processes."""

from __future__ import annotations

import sqlite3
import threading
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from time import perf_counter
from typing import TYPE_CHECKING, Literal

from .model import Model, Unavailable, model_dir, require_model, selected
from .ranking import (
    WINDOW,
    break_ties,
    expand,
    expression,
    fuse,
    identifier_rows,
    identifiers,
    residual,
    with_corrections,
)
from .store import (
    Json,
    Store,
    correction_links,
    event_rows,
    identifier,
    lexical_hits,
    preview,
    search_terms,
    snippets,
)

if TYPE_CHECKING:
    from .vectors import Encoder, Hit, Matrix, State

Mode = Literal["hybrid", "lexical", "semantic"]


@dataclass
class Matches:
    query: str
    through: int
    global_hits: dict[int, Hit]
    anchors: list[str]
    scoped: dict[int, Hit]
    eligible: int


def elapsed(start: float) -> float:
    return round((perf_counter() - start) * 1000, 3)


def load_encoder(directory: Path, model: Model | None = None) -> Encoder:
    model = model or selected()
    require_model(directory, model)
    try:
        from .encoder import OnnxEncoder

        return OnnxEncoder(directory, model)
    except Exception as exc:
        raise Unavailable(
            "Unable to start the local encoder. Check the model and runtime."
        ) from exc


class SearchEngine:
    """A space-scoped model and matrix. No inference on capture, remember or resume."""

    def __init__(
        self,
        store: Store,
        *,
        directory: Path | None = None,
        model: Model | None = None,
        read_only: bool = False,
        background: bool = False,
        encoder: Encoder | None = None,
        idle_seconds: int = 0,
    ):
        self.store = store
        self.model = model or selected()
        self.directory = model_dir(directory, self.model)
        self.read_only = read_only
        self.encoder = encoder
        self.matrix: Matrix | None = None
        self.lock = threading.Lock()
        self.stop = threading.Event()
        self.pool = ThreadPoolExecutor(1) if background and not read_only else None
        self.job: Future[State] | None = None
        if idle_seconds < 0:
            raise ValueError("Use a nonnegative model idle interval.")
        self.idle_seconds = idle_seconds if encoder is None else 0
        self.timer: threading.Timer | None = None
        self.last_use = 0.0

    def close(self) -> None:
        self.stop.set()
        with self.lock:
            if self.timer:
                self.timer.cancel()
                self.timer = None
        if self.pool:
            self.pool.shutdown(wait=True, cancel_futures=True)
        self.matrix = None
        self.encoder = None

    def _schedule(self, delay: float) -> None:
        self.timer = threading.Timer(delay, self._expire)
        self.timer.daemon = True
        self.timer.start()

    def _expire(self) -> None:
        with self.lock:
            self.timer = None
            if self.stop.is_set():
                return
            remaining = self.last_use + self.idle_seconds - perf_counter()
            if remaining > 0 or (self.job and not self.job.done()):
                self._schedule(max(remaining, 1.0))
                return
            self.matrix = None
            self.encoder = None

    def _ready(self) -> Encoder:
        if self.encoder is None:
            self.encoder = load_encoder(self.directory, self.model)
        return self.encoder

    def index(self, *, rebuild: bool = False, status: bool = False) -> Json:
        from .vectors import build, head, state

        start = perf_counter()
        if not status:
            if self.read_only:
                raise ValueError("Read-only mode cannot persist vectors.")
            build(self.store, self._ready(), rebuild=rebuild)
        with self.store.transaction() as db:
            current = state(db)
            target = head(db)
        selected_key = self.encoder.key if self.encoder is not None else self.model.key
        return {
            "space": self.store.space,
            "through": current.through,
            "head": target,
            "pending_events": target - current.through,
            "passages": current.total,
            "model": current.model or None,
            "selected_model": selected_key,
            "rebuild_required": bool(current.model and current.model != selected_key),
            "elapsed_ms": elapsed(start),
        }

    def _semantic(self, query: str, topic: str | None, timing: Json, mode: Mode) -> Matches:
        start = perf_counter()
        encoder = self._ready()
        from .vectors import BACKLOG, Matrix, build, head, pending, state

        timing["model_load"] = elapsed(start)
        start = perf_counter()
        if self.job:
            if not self.job.done():
                raise Unavailable("Index is building in the background. Retry search shortly.")
            finished, self.job = self.job, None
            finished.result()
        if self.matrix is None:
            self.matrix = Matrix(encoder.dimensions)

        def prepare(db: sqlite3.Connection, through: int):
            # A warm query can resolve aliases, identifiers and the index
            # watermark in the same short snapshot before inference.
            expanded = expand(db, query)
            if expanded != query:
                search_terms(expanded, 1, 0, semantic=mode == "semantic")
            anchors = identifiers(expanded) if mode == "hybrid" else []
            eligible = []
            if anchors:
                tick = perf_counter()
                eligible = identifier_rows(db, anchors, topic, through)
                timing["identifier_filter"] = elapsed(tick)
            return expanded, anchors, eligible

        through = target = None
        if not self.read_only:
            with self.store.transaction() as db:
                saved = state(db)
                target = head(db)
                large = saved.through < target and pending(db, saved.through, target)
                if self.matrix.loaded == saved and saved.through == target:
                    through = target
                    expanded, anchors, eligible = prepare(db, through)
            if large:
                if not self.pool:
                    raise Unavailable(BACKLOG)
                self.job = self.pool.submit(
                    build, self.store, encoder, cancelled=self.stop.is_set, target=target
                )
                raise Unavailable("Index is building in the background. Retry search shortly.")
            if saved.through < target:
                build(self.store, encoder, target=target)
        if through is None:
            through = self.matrix.sync(
                self.store, encoder, read_only=self.read_only, required_through=target
            )
            with self.store.transaction() as db:
                expanded, anchors, eligible = prepare(db, through)
        timing["index_sync"] = round(elapsed(start) - timing.get("identifier_filter", 0), 3)
        start = perf_counter()
        vector = encoder.query(residual(expanded) if len(eligible) > 1 else expanded)
        timing["query_embedding"] = elapsed(start)
        start = perf_counter()
        hits, scoped = self.matrix.ranked(vector, topic, WINDOW, eligible)
        timing["vector_search"] = elapsed(start)
        return Matches(
            expanded,
            through,
            {hit.event_id: hit for hit in hits},
            anchors,
            {hit.event_id: hit for hit in scoped},
            len(eligible),
        )

    def search(
        self,
        query: str,
        *,
        topic: str | None = None,
        limit: int = 10,
        offset: int = 0,
        mode: Mode = "hybrid",
        explain: bool = False,
    ) -> Json:
        start = perf_counter()
        terms = search_terms(query, limit, offset, semantic=mode == "semantic")
        if topic is not None:
            identifier(topic, "topic")
        if mode not in ("hybrid", "lexical", "semantic"):
            raise ValueError("Use hybrid, lexical or semantic.")
        timing: Json = {}
        reason = None
        used = mode
        anchors = []
        if mode != "lexical":
            try:
                # MCP can dispatch simultaneous calls on different threads.
                with self.lock:
                    try:
                        hits = self._semantic(query, topic, timing, mode)
                        encoder = self.encoder
                    finally:
                        if self.idle_seconds and self.encoder is not None:
                            self.last_use = perf_counter()
                            if not self.timer:
                                self._schedule(self.idle_seconds)
            except (Unavailable, OSError, sqlite3.OperationalError) as exc:
                message = str(exc) if isinstance(exc, Unavailable) else "Local index unavailable."
                if mode == "semantic":
                    raise Unavailable(message) from exc
                reason, used = message, "lexical"
                with self.store.transaction() as db:
                    query = expand(db, query)
                anchors = identifiers(query)
        if used == "lexical":
            tick = perf_counter()
            result = self.store.search(
                query,
                topic=topic,
                limit=limit,
                offset=offset,
                fallback=reason is not None,
                anchors=anchors,
            )
            timing["lexical"] = elapsed(tick)
            for pos, item in enumerate(result["matches"], offset + 1):
                item["via"] = ["lexical"]
                if explain:
                    item["ranking"] = {"lexical_rank": pos}
        else:
            if hits.query != query:
                terms = search_terms(hits.query, limit, offset, semantic=mode == "semantic")
            result = self._ranked(terms, hits, topic, used, offset, limit, explain, timing)
        result.update(requested_mode=mode, mode=used)
        if reason:
            result["fallback_reason"] = reason
        if explain:
            timing["total"] = elapsed(start)
            result["timing_ms"] = timing
            if used != "lexical" and encoder is not None:
                result["encoder"] = encoder.key
                result["dimensions"] = encoder.dimensions
        return result

    def _ranked(
        self,
        terms: list[str],
        hits: Matches,
        topic: str | None,
        mode: Mode,
        offset: int,
        limit: int,
        explain: bool,
        timing: Json,
    ) -> Json:
        through = hits.through
        dense = hits.global_hits
        tick = perf_counter()
        with self.store.transaction() as db:
            timing["db_open"] = elapsed(tick)
            tick = perf_counter()
            words = {}
            if mode == "hybrid" and not hits.anchors:
                words = lexical_hits(db, expression(terms), topic, WINDOW, through=through)
            timing["lexical"] = elapsed(tick) if mode == "hybrid" else 0.0
            tick = perf_counter()
            ranks = fuse(list(words), list(dense), set())
            order = list(ranks)
            context: Json = {}
            overlap = {}
            if mode == "hybrid":
                if hits.scoped:
                    # Do not give a second vote for the same identifier in BM25.
                    selected_ids, overlap, close = break_ties(
                        db, terms, hits.scoped, list(hits.scoped)
                    )
                    order = selected_ids + [key for key in dense if key not in hits.scoped]
                    if hits.eligible > WINDOW:
                        order = selected_ids
                    context["identifier_matches"] = hits.eligible
                    if len(close) > 1:
                        context["close_candidates"] = close
                elif hits.anchors:
                    context["identifier_not_found"] = True
                elif not words:
                    order, overlap, close = break_ties(db, terms, dense, order)
                    if len(close) > 1:
                        context["close_candidates"] = close
            corrections = correction_links(db, order, through)
            if mode == "hybrid":
                order = with_corrections(order, corrections)
            timing["ranking"] = elapsed(tick)
            tick = perf_counter()
            selected = order[offset : offset + limit]
            rows = event_rows(db, selected)
            if hits.scoped:
                words = snippets(
                    db, expression(hits.anchors), [i for i in selected if i in hits.scoped]
                )
        matches = []
        for key in selected:
            row = rows[key]
            item = preview(row, 200)
            via = []
            rank = ranks.get(key)
            if key in words:
                via.append("lexical")
                item["normalized_hit"] = words[key]
            hit = hits.scoped.get(key) or dense.get(key)
            if hit is not None:
                via.append("semantic")
                end = min(hit.end, hit.start + 500)
                # Avoid returning a short transcript twice in the same MCP response.
                item["passage"] = {"offset": hit.start, "end": hit.end, "truncated": end < hit.end}
                if hit.end > len(item["text"]):
                    item["passage"]["text"] = row["content"][hit.start : end]
            if item["kind"] == "correction":
                via.append("correction")
            if key in overlap:
                via.append("prefix")
            item.update(via=via, corrections=corrections.get(key, []))
            if explain:
                item["ranking"] = {
                    "lexical_rank": rank.lexical if rank else None,
                    "semantic_rank": rank.semantic if rank else None,
                    "cosine": round(hit.score, 6) if hit else None,
                    "rrf": round(rank.score, 8)
                    if rank and mode == "hybrid" and not hits.anchors
                    else None,
                    "identifier_match": key in hits.scoped,
                    "shared_prefixes": overlap.get(key, 0),
                }
            matches.append(item)
        timing["previews"] = elapsed(tick)
        return {
            **context,
            "matches": matches,
            "next_offset": offset + limit if offset + limit < len(order) else None,
            "through": through,
            "candidate_limit_per_method": WINDOW,
            "window_full": max(len(words), len(dense), hits.eligible) >= WINDOW,
        }
