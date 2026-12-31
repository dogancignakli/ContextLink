"""Durable event history. Each named space owns one database."""

from __future__ import annotations

import base64
import json
import re
import sqlite3
import time
from collections import defaultdict
from collections.abc import Generator
from contextlib import closing, contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .revisions import latest, pending, valid_ids
from .schema import BLOCK_SIZE, VERSION, digest, initialize, normalize, write_blocks

MAX_BLOB = 32 * 1024 * 1024
MAX_CHUNK = 32768
KINDS = ("observation", "decision", "constraint", "progress", "question", "correction")
Json = dict[str, Any]


class Conflict(ValueError):
    """A retry has different data, or the caller has an outdated revision."""


def now() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds")


def encoded(value: Any) -> str:
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    )


def identifier(value: object, label: str) -> str:
    if (
        not isinstance(value, str)
        or not value.strip()
        or len(value) > 200
        or not value.isprintable()
    ):
        raise ValueError(f"Invalid {label}. Use 1–200 printable characters.")
    return value


def search_terms(query: str, limit: int, offset: int, *, semantic: bool = False) -> list[str]:
    if len(query) > 500 or not 1 <= limit <= 30 or not 0 <= offset < 2**63:
        raise ValueError("Use up to 500 characters, a limit of 1–30 and a nonnegative offset.")
    terms = re.findall(r"[^\W_]+", normalize(query))
    if not terms or (not semantic and len(terms) > 24):
        raise ValueError("Use 1–24 search terms.")
    return terms


def lexical_hits(
    db: sqlite3.Connection,
    match: str,
    topic: str | None,
    limit: int,
    offset: int = 0,
    through: int | None = None,
) -> dict[int, str]:
    # Quote tokens before calling this function. Never accept user-supplied FTS syntax.
    # Drive the join from FTS. A rowid IN (SELECT ...topic...) can rerun FTS per event.
    sql = "SELECT words.rowid FROM words"
    if topic is not None:
        sql += " CROSS JOIN events e ON e.id=words.rowid"
    sql += " WHERE words MATCH ?"
    params: list[Any] = [match]
    if topic is not None:
        sql += " AND e.topic=?"
        params.append(topic)
    if through is not None:
        sql += " AND words.rowid<=?"
        params.append(through)
    sql += " ORDER BY rank,words.rowid DESC LIMIT ? OFFSET ?"
    ids = [r[0] for r in db.execute(sql, (*params, limit, offset))]
    return snippets(db, match, ids)


def snippets(db: sqlite3.Connection, match: str, ids: list[int]) -> dict[int, str]:
    if not ids:
        return {}
    # Generate snippets only for selected rows, even for a very common term.
    marks = ",".join("?" for _ in ids)
    found = dict(
        db.execute(
            f"""SELECT rowid,snippet(words,0,'[',']','…',24) FROM words
            WHERE words MATCH ? AND rowid IN ({marks})""",
            (match, *ids),
        )
    )
    return {i: found[i][:500] for i in ids}


def event_rows(db: sqlite3.Connection, ids: list[int]) -> dict[int, sqlite3.Row]:
    if not ids:
        return {}
    marks = ",".join("?" for _ in ids)
    return {r["id"]: r for r in db.execute(f"SELECT * FROM events WHERE id IN ({marks})", ids)}


def database(home: Path, space: str) -> Path:
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,62}", space):
        raise ValueError("Use a lowercase space name (a-z, 0-9, -, _), up to 63 characters.")
    return home.expanduser().resolve() / (space + ".sqlite3")


def preview(row: sqlite3.Row, size: int = 350) -> Json:
    info = json.loads(row["details"])
    result = {k: row[k] for k in ("id", "topic", "kind", "source", "session", "saved_at")}
    result.update(
        text=row["content"][:size],
        truncated=len(row["content"]) > size,
        length=len(row["content"]),
        files=len(info.get("files", [])),
    )
    for field in ("at", "references", "missing", "previous"):
        if field in info:
            result[field] = info[field]
    return result


def correction_links(
    db: sqlite3.Connection, candidates: list[int], through: int
) -> dict[int, list[int]]:
    """Only a correction note with references establishes an edge. Never infer one from dates."""
    # Candidate rows already obey the topic filter. A legacy correction may
    # live elsewhere, and must still be visible on the original record.
    sql = """WITH RECURSIVE matches(id) AS (
                 SELECT value FROM json_each(?)
                 UNION SELECT event FROM links JOIN matches ON target=id
                       WHERE correction=1 AND event<=?
             )
             SELECT target,event FROM matches JOIN links ON event=id
             WHERE correction=1 ORDER BY event DESC"""
    links: dict[int, list[int]] = defaultdict(list)
    for ref, correction in db.execute(sql, (encoded(candidates), through)):
        links[ref].append(correction)
    return links


def event_hash(*fields: str) -> str:
    return digest(encoded(fields).encode())


class Store:
    def __init__(self, home: Path, space: str, *, read_only: bool = False):
        self.space = space
        self.path = database(home, space)
        self.read_only = read_only
        if self.path.is_symlink():
            raise ValueError("Database must not be a symlink.")
        if self.read_only:
            with closing(self.connect()) as db:
                if db.execute("PRAGMA user_version").fetchone()[0] != VERSION:
                    raise ValueError(
                        "Read-only server requires a current schema. Run verify with write access first."
                    )
            return
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        if not self.path.exists():
            self.path.touch(mode=0o600, exist_ok=True)
        # Concurrent PRAGMA journal_mode changes can return SQLITE_BUSY immediately,
        # even with busy_timeout configured. Retry only this idempotent bootstrap.
        for attempt in range(7):
            try:
                self._initialize()
                break
            except sqlite3.OperationalError as exc:
                if getattr(exc, "sqlite_errorcode", 0) & 255 != sqlite3.SQLITE_BUSY or attempt == 6:
                    raise
                time.sleep(0.01 * 2**attempt)

    def _initialize(self) -> None:
        with closing(self.connect()) as db:
            initialize(db)

    def connect(self) -> sqlite3.Connection:
        path = self.path.as_uri() + "?mode=ro" if self.read_only else self.path
        db = sqlite3.connect(path, uri=self.read_only, timeout=5, isolation_level=None)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA query_only=ON" if self.read_only else "PRAGMA synchronous=FULL")
        return db

    @contextmanager
    def transaction(self, *, write: bool = False) -> Generator[sqlite3.Connection]:
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield db

    @staticmethod
    def head(db: sqlite3.Connection, topic: str) -> int:
        return db.execute(
            "SELECT coalesce(max(id),0) FROM events WHERE topic=?", (topic,)
        ).fetchone()[0]

    @staticmethod
    def append(
        db: sqlite3.Connection,
        *,
        source: str,
        session: str,
        key: str,
        topic: str,
        kind: str,
        content: str,
        details: Json,
        objects: dict[str, bytes] | None = None,
    ) -> Json:
        for label, value in (
            ("source", source),
            ("session", session),
            ("key", key.removeprefix("note:") if kind in (*KINDS, "handoff") else key),
            ("topic", topic),
        ):
            identifier(value, label)
        fields = (source, session, key, topic, kind, content, encoded(details))
        sig = event_hash(*fields)
        prior = db.execute(
            "SELECT id,digest FROM events WHERE source=? AND session=? AND event_key=?", fields[:3]
        ).fetchone()
        if prior:
            # Normalize only the two fields whose representation changed in v2.
            if prior["digest"] != sig and kind in (*KINDS, "handoff"):
                raw = db.execute(
                    "SELECT details FROM events WHERE id=?", (prior["id"],)
                ).fetchone()[0]
                legacy = json.loads(raw)
                legacy["references"] = valid_ids(legacy.get("references"))
                if kind == "handoff":
                    legacy.setdefault("reviewed_corrections", [])
                if legacy == details:
                    sig = event_hash(*fields[:-1], raw)
            if prior["digest"] != sig:
                raise Conflict(
                    f"Key already identifies different event {prior['id']}. Nothing overwritten."
                )
            return {"id": prior["id"], "duplicate": True}
        if kind == "handoff":
            current = Store.head(db, topic)
            if current != details["previous"]:
                raise Conflict(
                    f"Stale handoff. Current head is {current}. Read resume and reconcile first."
                )
        references = valid_ids(details.get("references"))
        for ref in references:
            target = db.execute("SELECT topic FROM events WHERE id=?", (ref,)).fetchone()
            if not target:
                raise ValueError(f"Unknown reference {ref}")
            if kind == "correction" and target["topic"] != topic:
                raise ValueError(f"Write the correction in the same topic as event {ref}.")
        if kind == "handoff":
            required = pending(db, topic, latest(db, topic), references)
            reviewed = set(valid_ids(details.get("reviewed_corrections")))
            if reviewed - required:
                raise ValueError(
                    "Only acknowledge corrections reported by resume for these sources."
                )
            missing = required - reviewed - set(references)
            if missing:
                raise Conflict(
                    f"Review corrections {sorted(missing)[:20]}. Call resume with the proposed "
                    "references, read_event, then pass reviewed_corrections with the revised handoff."
                )
        for file in details.get("files", []):
            sha = file["sha256"]
            data = (objects or {})[sha]
            if len(data) > MAX_BLOB or file["size"] != len(data) or digest(data) != sha:
                raise ValueError("Attachment size or digest mismatch.")
            if db.execute("INSERT OR IGNORE INTO objects VALUES (?,?)", (sha, data)).rowcount:
                write_blocks(db, sha, data)
        cur = db.execute(
            "INSERT INTO events(source,session,event_key,topic,kind,content,details,digest,saved_at) VALUES(?,?,?,?,?,?,?,?,?)",
            (*fields, sig, now()),
        )
        db.execute(
            "INSERT INTO words(rowid,body) VALUES (?,?)",
            (cur.lastrowid, normalize(content)),
        )
        return {"id": cur.lastrowid, "duplicate": False}

    def record(
        self,
        *,
        source: str,
        session: str,
        key: str,
        topic: str,
        kind: str,
        text: str,
        references: list[int] | None = None,
        previous: int | None = None,
        reviewed_corrections: list[int] | None = None,
    ) -> Json:
        identifier(key, "key")
        if not text.strip() or len(text) > 100_000:
            raise ValueError("Write 1–100000 characters or split the note.")
        if kind not in (*KINDS, "handoff") or (kind == "handoff") != (previous is not None):
            raise ValueError("Only a handoff has a previous revision.")
        references = valid_ids(references)
        if len(references) > 50:
            raise ValueError("At most 50 event references per entry.")
        if kind == "correction" and not references:
            raise ValueError("Link the event being corrected.")
        details: Json = {"references": references or []}
        if previous is not None:
            details["previous"] = previous
            details["reviewed_corrections"] = sorted(valid_ids(reviewed_corrections))
        elif reviewed_corrections is not None:
            raise ValueError("Only a handoff can acknowledge corrections.")
        with self.transaction(write=True) as db:
            return self.append(
                db,
                source=source,
                session=session,
                key="note:" + key,
                topic=topic,
                kind=kind,
                content=text,
                details=details,
            )

    def resume(
        self, topic: str = "main", limit: int = 6, references: list[int] | None = None
    ) -> Json:
        identifier(topic, "topic")
        if not 1 <= limit <= 20:
            raise ValueError("Use a limit of 1–20.")
        with self.transaction() as db:
            head = self.head(db, topic)
            checkpoint = latest(db, topic)
            proposed = valid_ids(references)
            if len(proposed) > 50:
                raise ValueError("At most 50 event references per entry.")
            for ref in proposed:
                if not db.execute("SELECT 1 FROM events WHERE id=?", (ref,)).fetchone():
                    raise ValueError(f"Unknown reference {ref}")
            checkpoint_id = checkpoint["id"] if checkpoint else 0
            recent = db.execute(
                "SELECT * FROM events WHERE topic=? AND id>? ORDER BY id DESC LIMIT ?",
                (topic, checkpoint_id, limit),
            ).fetchall()
            count = db.execute(
                "SELECT count(*) FROM events WHERE topic=? AND id>?", (topic, checkpoint_id)
            ).fetchone()[0]
            # Surface older corrections and constraints even after a new summary.
            landmarks = db.execute(
                """SELECT * FROM events WHERE topic=?
                   AND kind IN ('constraint','decision','correction','question')
                   ORDER BY id DESC LIMIT 8""",
                (topic,),
            ).fetchall()
            user_message = db.execute(
                "SELECT * FROM events WHERE topic=? AND kind IN ('user','prompt_snapshot') ORDER BY id DESC LIMIT 1",
                (topic,),
            ).fetchone()
            missed = db.execute(
                "SELECT coalesce(sum(skipped_tools),0),coalesce(sum(omissions),0) FROM imports WHERE topic=?",
                (topic,),
            ).fetchone()
            errors = db.execute("SELECT * FROM capture_errors LIMIT 10").fetchall()
            return {
                "space": self.space,
                "topic": topic,
                "head": head,
                "handoff": preview(checkpoint, 3000) if checkpoint else None,
                "handoff_id": checkpoint_id,
                "pending_corrections": sorted(pending(db, topic, checkpoint, proposed)),
                "last_user_message": preview(user_message, 1000) if user_message else None,
                "recent_notes": [preview(r) for r in landmarks],
                "since_handoff": count,
                "recent": [preview(r) for r in reversed(recent)],
                "earlier_omitted": count - len(recent),
                "capture": {
                    "redacted_events": db.execute(
                        "SELECT count(*) FROM events WHERE topic=? AND kind='redacted'", (topic,)
                    ).fetchone()[0],
                    "skipped_tool_records": missed[0],
                    "missing_parts": missed[1],
                    "space_errors": [dict(e) for e in errors],
                },
            }

    def topics(self) -> Json:
        with self.transaction() as db:
            rows = db.execute("""SELECT topic,max(id) AS head,count(*) AS events,
                coalesce(max(id) FILTER(WHERE kind='handoff'),0) AS handoff_id
                FROM events GROUP BY topic ORDER BY head DESC""")
            return {"space": self.space, "topics": [dict(r) for r in rows]}

    def history(
        self,
        *,
        after: int = 0,
        topic: str | None = None,
        session: str | None = None,
        source: str | None = None,
        kind: str | None = None,
        limit: int = 20,
    ) -> Json:
        if after < 0 or not 1 <= limit <= 50:
            raise ValueError("after must be nonnegative and limit must be 1–50.")
        query = "SELECT * FROM events WHERE id>?"
        args: list[Any] = [after]
        for column, value in (
            ("topic", topic),
            ("source", source),
            ("session", session),
            ("kind", kind),
        ):
            if value is not None:
                query += f" AND {column}=?"
                args.append(value)
        with self.transaction() as db:
            rows = db.execute(query + " ORDER BY id LIMIT ?", (*args, limit + 1)).fetchall()
        return {
            "events": [preview(r) for r in rows[:limit]],
            "next_after": rows[limit - 1]["id"] if len(rows) > limit else None,
        }

    def search(
        self,
        query: str,
        *,
        topic: str | None = None,
        limit: int = 10,
        offset: int = 0,
        fallback: bool = False,
        anchors: list[str] | None = None,
    ) -> Json:
        """The unbounded, strict FTS5 baseline. MCP uses SearchEngine by default."""
        tokens = search_terms(query, limit, offset)
        strategies = [("exact", " AND ".join(f'"{word}"' for word in tokens))]
        if fallback and anchors:
            strategies = [("identifier", " AND ".join(f'"{key}"' for key in anchors))]
        elif fallback:
            prefixes = [f'"{t}"*' if len(t) >= 4 else f'"{t}"' for t in tokens]
            strategies.append(("prefix", " AND ".join(prefixes)))
            meaningful = [f'"{t}"*' for t in tokens if len(t) >= 4]
            if meaningful and len(tokens) > 1:
                strategies.append(("partial", " OR ".join(meaningful)))
        with self.transaction() as db:
            for name, match in strategies:
                strategy = name
                hits = lexical_hits(db, match, topic, limit + 1, offset)
                # Preserve one strategy across all pages, including an empty last page.
                if hits or (offset and len(strategies) > 1 and lexical_hits(db, match, topic, 1)):
                    break
            ids = list(hits)[:limit]
            rows = event_rows(db, ids)
            corrections = correction_links(db, ids, 2**63 - 1)
        return {
            **({"lexical_strategy": strategy} if fallback else {}),
            "matches": [
                {
                    **preview(rows[i], 200),
                    "normalized_hit": hits[i],
                    "corrections": corrections.get(i, []),
                }
                for i in ids
            ],
            "next_offset": offset + limit if len(hits) > limit else None,
        }

    def read(self, event_id: int, offset: int = 0, limit: int = 8000) -> Json:
        with self.transaction() as db:
            row = db.execute("SELECT * FROM events WHERE id=?", (event_id,)).fetchone()
            if row is None:
                raise ValueError(f"Event {event_id} not found in this space.")
            corrections = db.execute(
                "SELECT event FROM links WHERE correction=1 AND target=? ORDER BY event",
                (event_id,),
            ).fetchall()
            if not 0 <= offset <= len(row["content"]) or not 1 <= limit <= MAX_CHUNK:
                raise ValueError(f"Invalid text offset or limit. Maximum {MAX_CHUNK} characters.")
            end = offset + limit
            return {
                **{
                    k: row[k]
                    for k in (
                        "id",
                        "topic",
                        "kind",
                        "source",
                        "session",
                        "event_key",
                        "saved_at",
                        "digest",
                    )
                },
                "details": json.loads(row["details"]),
                "corrections": [r[0] for r in corrections],
                "text": row["content"][offset:end],
                "length": len(row["content"]),
                "offset": offset,
                "next_offset": end if end < len(row["content"]) else None,
            }

    def blob(self, sha256: str) -> bytes:
        with self.transaction() as db:
            entry = db.execute("SELECT data FROM objects WHERE hash=?", (sha256,)).fetchone()
        if entry is None:
            raise ValueError("Attachment not found in this space.")
        data = entry[0]
        if digest(data) != sha256:
            raise ValueError("Damaged attachment. Restore a verified backup.")
        return data

    def attachment(self, sha256: str, offset: int = 0, limit: int = 12000) -> Json:
        # Verify only touched blocks in this read snapshot. A full verify()
        # still checks the original SHA-256 as well as every block.
        with self.transaction() as db:
            row = db.execute(
                "SELECT rowid,length(data) FROM objects WHERE hash=?", (sha256,)
            ).fetchone()
            if not row:
                raise ValueError("Attachment not found in this space.")
            rowid, size = row
            if not 0 <= offset <= size or not 1 <= limit <= 262144:
                raise ValueError("Invalid byte offset or limit. Maximum 262144 bytes.")
            end = min(offset + limit, size)
            start = offset - offset % BLOCK_SIZE
            data = bytearray()
            with db.blobopen("objects", "data", rowid, readonly=True) as stream:
                stream.seek(start)
                for pos in range(start, end, BLOCK_SIZE):
                    block = stream.read(BLOCK_SIZE)
                    expected = db.execute(
                        "SELECT digest FROM object_blocks WHERE hash=? AND offset=?", (sha256, pos)
                    ).fetchone()
                    if not expected or digest(block) != expected[0]:
                        raise ValueError("Damaged attachment. Restore a verified backup.")
                    data.extend(block)
        return {
            "sha256": sha256,
            "size": size,
            "offset": offset,
            "next_offset": end if end < size else None,
            "base64": base64.b64encode(data[offset - start : end - start]).decode(),
        }

    def verify(self) -> Json:
        with self.transaction() as db:
            if db.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise ValueError("SQLite integrity check failed.")
            events = files = 0
            for row in db.execute("SELECT * FROM events ORDER BY id"):
                k = row["id"]
                if k != events + 1:
                    raise ValueError(f"Discontinuous event history before {k}.")
                actual = event_hash(
                    *(
                        row[name]
                        for name in (
                            "source",
                            "session",
                            "event_key",
                            "topic",
                            "kind",
                            "content",
                            "details",
                        )
                    )
                )
                if actual != row["digest"]:
                    raise ValueError(f"Event {k} digest mismatch.")
                info = json.loads(row["details"])
                refs = set(info.get("references", []))
                actual_links = {
                    (link[0], link[1])
                    for link in db.execute(
                        "SELECT target,correction FROM links WHERE event=?", (k,)
                    )
                }
                if actual_links != {(ref, row["kind"] == "correction") for ref in refs}:
                    raise ValueError(f"Event {k} reference index mismatch.")
                word = db.execute("SELECT body FROM words WHERE rowid=?", (k,)).fetchone()
                if not word or word[0] != normalize(row["content"]):
                    raise ValueError(f"Search index mismatch at {k}.")
                for file in info.get("files", []):
                    found = db.execute(
                        "SELECT length(data) FROM objects WHERE hash=?", (file["sha256"],)
                    ).fetchone()
                    if not found or found[0] != file["size"]:
                        raise ValueError(f"Event {k} missing attachment.")
                events += 1
            if db.execute("SELECT count(*) FROM words").fetchone()[0] != events:
                raise ValueError("Search index and event counts differ.")
            for sha, data in db.execute("SELECT hash,data FROM objects"):
                if digest(data) != sha:
                    raise ValueError(f"Object {sha} is damaged.")
                chunks = dict(
                    db.execute("SELECT offset,digest FROM object_blocks WHERE hash=?", (sha,))
                )
                if chunks != {
                    i: digest(data[i : i + BLOCK_SIZE]) for i in range(0, len(data), BLOCK_SIZE)
                }:
                    raise ValueError(f"Object {sha} block index mismatch.")
                files += 1
            return {"space": self.space, "verified_events": events, "verified_files": files}


def spaces(home: Path) -> list[str]:
    """Listing a directory must never create, migrate or open unrelated workspaces for writing."""
    names = []
    for path in sorted(home.expanduser().glob("*.sqlite3")):
        if (
            path.is_symlink()
            or not path.is_file()
            or not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,62}", path.stem)
        ):
            continue
        try:
            with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
                if (
                    db.execute(
                        "SELECT count(*) FROM sqlite_master WHERE type='table' AND name IN ('events','imports','words','objects')"
                    ).fetchone()[0]
                    == 4
                ):
                    names.append(path.stem)
        except sqlite3.DatabaseError:
            continue
    return names
