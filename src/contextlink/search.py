"""Local search shared by the CLI and long-lived MCP processes."""

from __future__ import annotations

import sqlite3
import threading
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path
from time import perf_counter
from typing import TYPE_CHECKING, Literal

from .model import Model, Unavailable, model_dir, require_model, selected
from .ranking import (
    WINDOW,
    break_ties,
    candidates,
    fuse,
    identifiers,
    with_corrections,
)
from .store import Json, Store, correction_links, event_rows, identifier, preview, search_terms

if TYPE_CHECKING:
    from .vectors import Encoder, Hit, Matrix, State

Mode = Literal["hybrid", "lexical", "semantic"]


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

    def close(self) -> None:
        self.stop.set()
        if self.pool:
            self.pool.shutdown(wait=True, cancel_futures=True)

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

    def _semantic(self, query: str, topic: str | None, timing: Json) -> tuple[int, dict[int, Hit]]:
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
        through = target = None
        if not self.read_only:
            with self.store.transaction() as db:
                saved = state(db)
                target = head(db)
                large = saved.through < target and pending(db, saved.through, target)
                if self.matrix.loaded == saved and saved.through == target:
                    through = target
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
        timing["index_sync"] = elapsed(start)
        start = perf_counter()
        vector = encoder.query(query)
        timing["query_embedding"] = elapsed(start)
        start = perf_counter()
        hits = self.matrix.nearest(vector, topic, WINDOW)
        timing["vector_search"] = elapsed(start)
        return through, {hit.event_id: hit for hit in hits}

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
        terms = search_terms(query, limit, offset)
        if topic is not None:
            identifier(topic, "topic")
        if mode not in ("hybrid", "lexical", "semantic"):
            raise ValueError("Use hybrid, lexical or semantic.")
        timing: Json = {}
        reason = None
        used = mode
        if mode != "lexical":
            try:
                # MCP can dispatch simultaneous calls on different threads.
                with self.lock:
                    through, dense = self._semantic(query, topic, timing)
            except (Unavailable, OSError, sqlite3.OperationalError) as exc:
                message = str(exc) if isinstance(exc, Unavailable) else "Local index unavailable."
                if mode == "semantic":
                    raise Unavailable(message) from exc
                reason, used = message, "lexical"
        if used == "lexical":
            tick = perf_counter()
            result = self.store.search(query, topic=topic, limit=limit, offset=offset)
            timing["lexical"] = elapsed(tick)
            for pos, item in enumerate(result["matches"], offset + 1):
                item["via"] = ["lexical"]
                if explain:
                    item["ranking"] = {"lexical_rank": pos}
        else:
            result = self._ranked(
                query, terms, dense, through, topic, used, offset, limit, explain, timing
            )
        result.update(requested_mode=mode, mode=used)
        if reason:
            result["fallback_reason"] = reason
        if explain:
            timing["total"] = elapsed(start)
            result["timing_ms"] = timing
            if used != "lexical" and self.encoder is not None:
                result["encoder"] = self.encoder.key
                result["dimensions"] = self.encoder.dimensions
        return result

    def _ranked(
        self,
        query: str,
        terms: list[str],
        dense: dict[int, Hit],
        through: int,
        topic: str | None,
        mode: Mode,
        offset: int,
        limit: int,
        explain: bool,
        timing: Json,
    ) -> Json:
        tick = perf_counter()
        with self.store.transaction() as db:
            timing["db_open"] = elapsed(tick)
            tick = perf_counter()
            words, exact = (
                candidates(db, query, terms, topic, through) if mode == "hybrid" else ({}, set())
            )
            timing["lexical"] = elapsed(tick) if mode == "hybrid" else 0.0
            tick = perf_counter()
            ranks = fuse(list(words), list(dense), exact)
            corrections = correction_links(db, topic, through)
            order = list(ranks)
            context: Json = {}
            overlap = {}
            if mode == "hybrid":
                if not words and identifiers(query):
                    context["identifier_not_found"] = True
                elif not words:
                    order, overlap, close = break_ties(db, terms, dense, order)
                    if len(close) > 1:
                        context["close_candidates"] = close
                order = with_corrections(order, corrections)
            timing["ranking"] = elapsed(tick)
            tick = perf_counter()
            selected = order[offset : offset + limit]
            rows = event_rows(db, selected)
        matches = []
        for key in selected:
            row = rows[key]
            item = preview(row, 200)
            via = []
            rank = ranks.get(key)
            if key in words:
                via.append("lexical")
                item["normalized_hit"] = words[key]
            if key in dense:
                hit = dense[key]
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
                    "cosine": round(dense[key].score, 6) if key in dense else None,
                    "rrf": round(rank.score, 8) if rank and mode == "hybrid" else None,
                    "identifier_match": bool(rank and rank.identifier),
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
            "window_full": max(len(words), len(dense)) == WINDOW,
        }
