"""Online snapshot plus verified restore to a new space, without overwrites."""

import errno
import json
import os
import shutil
import sqlite3
import tempfile
from collections import defaultdict
from contextlib import closing
from pathlib import Path

from .revisions import valid_ids
from .schema import VERSION, normalize, write_blocks
from .store import Json, Store, database, encoded, event_hash


def _publish(tmp: Path, target: Path) -> None:
    try:
        os.link(tmp, target)
    except OSError as exc:
        if exc.errno not in {errno.EPERM, errno.ENOTSUP, errno.ENOSYS, errno.EXDEV, errno.EACCES}:
            raise
        # Some external drives do not support links. Exclusive creation
        # preserves no-clobber semantics, even with concurrent publishers.
        with tmp.open("rb") as source:
            fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            try:
                with os.fdopen(fd, "wb") as dest:
                    shutil.copyfileobj(source, dest)
                    dest.flush()
                    os.fsync(dest.fileno())
            except BaseException:
                target.unlink(missing_ok=True)
                raise


def _copy(source: Path, target: Path, *, restoring: bool = False) -> Json:
    if not source.is_file() or source.is_symlink():
        raise ValueError("Select an existing regular SQLite file.")
    _require_new(target)
    uri = source.resolve().as_uri() + "?mode=ro"
    if restoring:
        # immutable=1 is only valid for a standalone snapshot, never a
        # running database with potentially uncheckpointed transactions.
        if any(os.path.lexists(str(source) + suffix) for suffix in ("-wal", "-journal", "-shm")):
            raise ValueError("Restore a standalone snapshot. Use backup for a live database.")
        uri += "&immutable=1"
    with tempfile.TemporaryDirectory(dir=target.parent) as folder:
        tmp = Path(folder) / "check.sqlite3"
        with (
            closing(sqlite3.connect(uri, uri=True)) as src,
            closing(sqlite3.connect(tmp)) as dst,
        ):
            if src.execute("PRAGMA user_version").fetchone()[0] not in (1, VERSION):
                raise ValueError("Unsupported backup version.")
            src.backup(dst)
        tmp.chmod(0o600)
        checked = Store(tmp.parent, "check")
        result = checked.verify()
        with closing(checked.connect()) as db:
            db.execute("PRAGMA journal_mode=WAL" if restoring else "PRAGMA journal_mode=DELETE")
        with tmp.open("rb") as snapshot:
            os.fsync(snapshot.fileno())
        _publish(tmp, target)
        return {
            "path": str(target),
            "verified_events": result["verified_events"],
            "verified_files": result["verified_files"],
        }


def backup(home: Path, space: str, file: Path) -> Json:
    return _copy(database(home, space), file.expanduser().absolute())


def restore(home: Path, space: str, file: Path) -> Json:
    return _copy(file.expanduser(), database(home, space), restoring=True)


def _require_new(target: Path) -> None:
    if any(os.path.lexists(str(target) + suffix) for suffix in ("", "-wal", "-shm", "-journal")):
        raise FileExistsError("Destination exists. Choose a new file or space.")
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)


def _redaction_set(db: sqlite3.Connection, ids: list[int]) -> set[int]:
    """Also remove dependent notes and every reference to a selected object's bytes."""
    targets = set(valid_ids(ids))
    if not targets or db.execute(
        "SELECT count(*) FROM events WHERE id IN (SELECT value FROM json_each(?))", (encoded(ids),)
    ).fetchone()[0] != len(targets):
        raise ValueError("Select at least one existing event to redact.")
    # Build a graph from immutable event details, independent of derived indexes.
    # Use one hub per source line or attachment to avoid a quadratic join.
    dependencies: dict[int, set[int]] = defaultdict(set)
    hubs: dict[tuple, int] = {}
    for event, source, session, key, kind, raw in db.execute(
        "SELECT id,source,session,event_key,kind,details FROM events"
    ):
        info = json.loads(raw)
        for ref in (*info.get("references", []), *info.get("reviewed_corrections", [])):
            dependencies[ref].add(event)
        groups: list[tuple] = [("file", file["sha256"]) for file in info.get("files", [])]
        if key.startswith("line:") and "line" in info:
            groups.append(("line", source, session, info["line"]))
        if kind in ("prompt_snapshot", "stop_snapshot"):
            groups.append((kind, source, session, key.split(":")[1]))
        for group in groups:
            hub = hubs.setdefault(group, event)
            dependencies[hub].add(event)
            dependencies[event].add(hub)
    queue = list(targets)
    while queue:
        for linked in dependencies.get(queue.pop(), ()):
            if linked not in targets:
                targets.add(linked)
                queue.append(linked)
    return targets


def redact(store: Store, destination: str, ids: list[int]) -> Json:
    """Create a new database. Deleted bytes must never enter its pages or indexes."""
    target = database(store.path.parent, destination)
    _require_new(target)
    with tempfile.TemporaryDirectory(dir=target.parent) as folder:
        clean = Store(Path(folder), "clean")
        with store.transaction() as src, clean.transaction(write=True) as dst:
            remove = _redaction_set(src, ids)
            for e in src.execute("SELECT * FROM events ORDER BY id"):
                i = e["id"]
                if i in remove:
                    fields = (
                        "redacted",
                        "local",
                        str(i),
                        e["topic"],
                        "redacted",
                        "[redacted]",
                        encoded({"missing": True}),
                    )
                    values = (i, *fields, event_hash(*fields), e["saved_at"])
                else:
                    values = tuple(e)
                    for item in json.loads(e["details"]).get("files", []):
                        sha = item["sha256"]
                        if not dst.execute("SELECT 1 FROM objects WHERE hash=?", (sha,)).fetchone():
                            row = src.execute(
                                "SELECT data FROM objects WHERE hash=?", (sha,)
                            ).fetchone()
                            if not row:
                                raise ValueError("Missing attachment in source.")
                            dst.execute("INSERT INTO objects VALUES (?,?)", (sha, row[0]))
                            write_blocks(dst, sha, row[0])
                dst.execute("INSERT INTO events VALUES (?,?,?,?,?,?,?,?,?,?)", values)
                dst.execute("INSERT INTO words(rowid,body) VALUES (?,?)", (i, normalize(values[6])))
            # Preserve import positions so the next hook won't replay removed lines.
            for table in ("imports", "capture_errors", "closed_errors"):
                rows = src.execute(f"SELECT * FROM {table}")
                marks = ",".join("?" for _ in rows.description)
                dst.executemany(f"INSERT INTO {table} VALUES ({marks})", rows)
        result = clean.verify()
        with clean.path.open("rb") as snapshot:
            os.fsync(snapshot.fileno())
        _publish(clean.path, target)
        return result | {"space": destination, "redacted_ids": sorted(remove)}
