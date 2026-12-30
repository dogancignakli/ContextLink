"""Combine ranks, preserve identifiers and follow explicit corrections."""

from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass
from typing import TYPE_CHECKING

from .store import lexical_hits, normalize

if TYPE_CHECKING:
    from .vectors import Hit

WINDOW = 64
RRF_K = 60
CLOSE_GAP = 0.01


def identifiers(query: str) -> list[str]:
    """Select mixed letter/number keys, e.g. PR-841, V2 and AB_91. Keep FTS operators inert."""
    words = re.findall(r"[^\W_]+(?:[-_.][^\W_]+)*", normalize(query))
    return [
        " ".join(re.findall(r"[^\W_]+", word))
        for word in words
        if any(c.isalpha() for c in word) and any(c.isdigit() for c in word)
    ]


def candidates(
    db: sqlite3.Connection, query: str, terms: list[str], topic: str | None, through: int
) -> tuple[dict[int, str], set[int]]:
    """An identifier in a long question can match even if the surrounding words do not."""
    anchors = identifiers(query)
    expression = " AND ".join(f'"{t}"' for t in (anchors or terms))
    hits = lexical_hits(db, expression, topic, WINDOW, through=through)
    if not anchors:
        return hits, set()
    if not hits and len(anchors) > 1:
        hits = lexical_hits(
            db, " OR ".join(f'"{a}"' for a in anchors), topic, WINDOW, through=through
        )
    return hits, set(hits)


@dataclass
class Rank:
    lexical: int | None = None
    semantic: int | None = None
    identifier: bool = False

    @property
    def score(self) -> float:
        return sum(1 / (RRF_K + r) for r in (self.lexical, self.semantic) if r is not None)


def fuse(lexical: list[int], semantic: list[int], exact: set[int]) -> dict[int, Rank]:
    ranks: dict[int, Rank] = {}
    for position, key in enumerate(lexical, 1):
        ranks[key] = Rank(lexical=position, identifier=key in exact)
    for position, key in enumerate(semantic, 1):
        ranks.setdefault(key, Rank()).semantic = position

    def priority(i: int) -> tuple:
        item = ranks[i]
        return (-item.identifier, -item.score, item.lexical or WINDOW + 1, -i)

    return {i: ranks[i] for i in sorted(ranks, key=priority)}


def break_ties(
    db: sqlite3.Connection, terms: list[str], dense: dict[int, Hit], order: list[int]
) -> tuple[list[int], dict[int, int], list[int]]:
    """Use limited spelling evidence only when no exact hit distinguishes nearby passages."""
    if not order:
        return [], {}, []
    best = dense[order[0]].score
    close = [i for i in order[:3] if best - dense[i].score <= CLOSE_GAP]
    prefixes = {t[:4] for t in terms if len(t) >= 4}
    if len(close) < 2 or len(prefixes) < 2:
        return order, {}, close
    overlap = {}
    for i in close:
        hit = dense[i]
        text = db.execute(
            "SELECT substr(content,?,?) FROM events WHERE id=?",
            (hit.start + 1, hit.end - hit.start, i),
        ).fetchone()[0]
        shared = prefixes & {t[:4] for t in re.findall(r"[^\W_]+", normalize(text))}
        if len(shared) >= 2:
            overlap[i] = len(shared)
    # Stable within a tie. One common word is too weak to reverse a semantic result.
    front = sorted(close, key=lambda i: -overlap.get(i, 0))
    return front + order[len(close) :], overlap, close


def with_corrections(order: list[int], links: dict[int, list[int]]) -> list[int]:
    """Visit newer corrections before each matched original, preserving all branches once."""
    result = []
    visited = set()
    for key in order:
        stack = [(key, False)]
        while stack:
            event, expanded = stack.pop()
            if expanded:
                result.append(event)
            elif event not in visited:
                visited.add(event)
                stack.append((event, True))
                stack.extend((child, False) for child in reversed(links.get(event, [])))
    return result
