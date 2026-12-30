"""Online snapshot plus verified restore to a new space, without overwrites."""

import os
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path

from .store import Json, Store, database


def _copy(source: Path, target: Path) -> Json:
    if not source.is_file() or source.is_symlink():
        raise ValueError("Select an existing regular SQLite file.")
    if (
        target.exists()
        or target.is_symlink()
        or any(Path(str(target) + suffix).exists() for suffix in ("-wal", "-shm", "-journal"))
    ):
        raise FileExistsError("Destination exists. Choose a new file or space.")
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target.parent) as folder:
        tmp = Path(folder) / "check.sqlite3"
        with (
            closing(sqlite3.connect(source.resolve().as_uri() + "?mode=ro", uri=True)) as src,
            closing(sqlite3.connect(tmp)) as dst,
        ):
            if src.execute("PRAGMA user_version").fetchone()[0] != 1:
                raise ValueError("Unsupported backup version.")
            src.backup(dst)
        tmp.chmod(0o600)
        result = Store(tmp.parent, "check").verify()
        with tmp.open("rb") as snapshot:
            os.fsync(snapshot.fileno())
        os.link(tmp, target)
        return {
            "path": str(target),
            "verified_events": result["verified_events"],
            "verified_files": result["verified_files"],
        }


def backup(home: Path, space: str, file: Path) -> Json:
    return _copy(database(home, space), file.expanduser().absolute())


def restore(home: Path, space: str, file: Path) -> Json:
    return _copy(file.expanduser(), database(home, space))
