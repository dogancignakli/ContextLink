"""Resolve handoff dependencies using the same SQLite snapshot as the caller."""

import json
import sqlite3


def valid_ids(values: list[int] | None) -> list[int]:
    if values is None:
        return []
    if not isinstance(values, list) or any(type(i) is not int or not 0 < i < 2**63 for i in values):
        raise ValueError("Expected positive integer event IDs.")
    return list(dict.fromkeys(values))


def latest(db: sqlite3.Connection, topic: str) -> sqlite3.Row | None:
    return db.execute(
        "SELECT * FROM events WHERE topic=? AND kind='handoff' ORDER BY id DESC LIMIT 1",
        (topic,),
    ).fetchone()


def _corrections(db: sqlite3.Connection, roots: list[int], through: int = 2**63 - 1) -> set[int]:
    if not roots:
        return set()
    # Follow evidence backwards and corrections forwards. UNION also handles
    # multiple paths to one source, including a correction of a correction.
    rows = db.execute(
        """
        WITH RECURSIVE relevant(id) AS (
            SELECT value FROM json_each(?)
            UNION SELECT target FROM links JOIN relevant ON event=id
            UNION SELECT event FROM links JOIN relevant ON target=id
                  WHERE correction=1 AND event<=?
        )
        SELECT id FROM relevant JOIN events USING(id) WHERE kind='correction'
    """,
        (json.dumps(roots), through),
    )
    return {r[0] for r in rows}


def pending(
    db: sqlite3.Connection, topic: str, previous: sqlite3.Row | None, proposed: list[int]
) -> set[int]:
    """A topic head cannot attest to another topic's source revisions."""
    checkpoint = previous["id"] if previous else 0
    info = json.loads(previous["details"]) if previous else {}
    # Old spaces can contain cross-topic corrections, including on events
    # never cited by the last summary. Preserve those links on upgrade.
    incoming = db.execute(
        """
        SELECT DISTINCT l.event FROM links l
        CROSS JOIN events src ON src.id=l.target JOIN events fix ON fix.id=l.event
        WHERE l.correction=1 AND src.topic=? AND fix.topic<>?
    """,
        (topic, topic),
    )
    roots = [row[0] for row in incoming]
    if checkpoint:
        roots.append(checkpoint)
    # A later correction can join previously unrelated branches. Only
    # evidence reachable at the time of the checkpoint was verified then.
    reviewed = set(info.get("references", []))
    if "reviewed_corrections" in info:
        reviewed.update(_corrections(db, roots, checkpoint))
    return _corrections(db, roots + proposed) - reviewed
