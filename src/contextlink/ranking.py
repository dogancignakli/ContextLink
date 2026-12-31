"""Combine ranks, preserve identifiers and follow explicit corrections."""

from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass
from typing import TYPE_CHECKING

from .store import Json, Store, identifier, normalize

if TYPE_CHECKING:
    from .vectors import Hit

WINDOW = 64
RRF_K = 60
CLOSE_GAP = 0.01


TOKEN = re.compile(r"[^\W_]+(?:[-_.][^\W_]+)*")


def identifiers(query: str) -> list[str]:
    """A separate numeric segment distinguishes PR-841 from labels such as v2 or mp3."""
    result = []
    for token in TOKEN.findall(normalize(query)):
        parts = re.split(r"[-_.]", token)
        if any(p.isdecimal() for p in parts) and any(p.isalpha() for p in parts):
            result.append(" ".join(parts))
    return list(dict.fromkeys(result))


def residual(query: str) -> str:
    """Use the code for selection and the remaining question for embedding."""
    stripped = TOKEN.sub(lambda m: " " if identifiers(m[0]) else m[0], query)
    stripped = " ".join(stripped.split())
    return stripped if any(c.isalnum() for c in stripped) else query


def aliases(
    store: Store, operation: str, term: str | None = None, expansion: str | None = None
) -> Json:
    with store.transaction(write=operation != "list") as db:
        if operation != "list":
            key = normalize(identifier(term, "term"))
            if not TOKEN.fullmatch(key):
                raise ValueError("An alias must be one word or code.")
            if operation == "set":
                value = identifier(expansion, "expansion")
                if not TOKEN.search(value):
                    raise ValueError("Use a searchable expansion.")
                db.execute("INSERT OR REPLACE INTO aliases VALUES (?,?)", (key, value))
            elif operation == "remove":
                db.execute("DELETE FROM aliases WHERE term=?", (key,))
            else:
                raise ValueError("Unknown alias operation.")
        return {"aliases": dict(db.execute("SELECT term,expansion FROM aliases ORDER BY term"))}


def expand(db: sqlite3.Connection, query: str) -> str:
    # One pass only. Replacements are local search inputs, never stored message edits.
    keys = {normalize(t) for t in TOKEN.findall(query)}
    if not keys:
        return query
    marks = ",".join("?" for _ in keys)
    mapping = dict(
        db.execute(f"SELECT term,expansion FROM aliases WHERE term IN ({marks})", tuple(keys))
    )
    return TOKEN.sub(lambda m: mapping.get(normalize(m[0]), m[0]), query) if mapping else query


def expression(anchors: list[str]) -> str:
    return " AND ".join(f'"{a}"' for a in anchors)


def identifier_rows(
    db: sqlite3.Connection, anchors: list[str], topic: str | None, through: int
) -> list[int]:
    """Find the entire eligible set BEFORE top-k selection. Skip BM25 and snippet extraction."""
    sql = "SELECT words.rowid FROM words"
    if topic is not None:
        sql += " CROSS JOIN events e ON e.id=words.rowid"
    sql += " WHERE words MATCH ? AND words.rowid<=?"
    args: list[object] = [expression(anchors), through]
    if topic is not None:
        sql += " AND e.topic=?"
        args.append(topic)
    return [r[0] for r in db.execute(sql, args)]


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
