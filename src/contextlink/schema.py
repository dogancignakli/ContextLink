"""Transactional schema upgrades. Event data and IDs survive index changes."""

import hashlib
import sqlite3
import unicodedata

VERSION = 2
BLOCK_SIZE = 64 * 1024

VERSION_ONE = """
CREATE TABLE IF NOT EXISTS events(
 id INTEGER PRIMARY KEY,source TEXT NOT NULL, session TEXT NOT NULL, event_key TEXT NOT NULL,
 topic TEXT NOT NULL, kind TEXT NOT NULL, content TEXT NOT NULL, details TEXT NOT NULL,
 digest TEXT NOT NULL,saved_at TEXT NOT NULL,UNIQUE(source,session,event_key)
) STRICT;
CREATE INDEX IF NOT EXISTS by_kind ON events(topic,kind,id);
CREATE INDEX IF NOT EXISTS by_topic ON events(topic,id);
CREATE INDEX IF NOT EXISTS by_session ON events(source,session,id);
CREATE INDEX IF NOT EXISTS correction_ids ON events(id) WHERE kind='correction';
CREATE TRIGGER IF NOT EXISTS no_edit BEFORE UPDATE ON events
 BEGIN SELECT RAISE(ABORT,'events are immutable'); END;
CREATE TRIGGER IF NOT EXISTS no_delete BEFORE DELETE ON events
 BEGIN SELECT RAISE(ABORT,'events are immutable'); END;
CREATE TABLE IF NOT EXISTS objects(hash TEXT PRIMARY KEY,data BLOB NOT NULL) STRICT;
CREATE VIRTUAL TABLE IF NOT EXISTS words USING fts5(body,tokenize='unicode61');
CREATE TABLE IF NOT EXISTS imports(
 source TEXT NOT NULL, session TEXT NOT NULL, topic TEXT NOT NULL,
 byte_offset INTEGER NOT NULL, lines INTEGER NOT NULL, fingerprint TEXT NOT NULL,
 include_tools INTEGER NOT NULL, skipped_tools INTEGER NOT NULL, omissions INTEGER NOT NULL,
 PRIMARY KEY(source,session)
) STRICT;
CREATE TABLE IF NOT EXISTS capture_errors(
 source TEXT NOT NULL, session TEXT NOT NULL,reason TEXT NOT NULL, PRIMARY KEY(source,session)
) STRICT;
PRAGMA user_version=1;
"""


def normalize(text: str) -> str:
    # Turkish spelling with dotted and dotless I should work with ASCII keyboards too.
    decomp = unicodedata.normalize("NFKD", text.casefold().replace("ı", "i"))
    return "".join(c for c in decomp if not unicodedata.combining(c))


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def write_blocks(db: sqlite3.Connection, sha: str, data: bytes) -> None:
    db.executemany(
        "INSERT INTO object_blocks VALUES (?,?,?)",
        (
            (sha, pos, digest(data[pos : pos + BLOCK_SIZE]))
            for pos in range(0, len(data), BLOCK_SIZE)
        ),
    )


def _upgrade(db: sqlite3.Connection) -> None:
    db.execute("""CREATE TABLE links(
        event INTEGER NOT NULL, target INTEGER NOT NULL, correction INTEGER NOT NULL,
        PRIMARY KEY(event,target)) STRICT, WITHOUT ROWID""")
    db.execute("CREATE INDEX incoming ON links(target,event) WHERE correction=1")
    db.execute("""INSERT OR IGNORE INTO links
        SELECT e.id, r.value, e.kind='correction'
        FROM events e, json_each(e.details,'$.references') r""")
    db.execute("""CREATE TRIGGER link_event AFTER INSERT ON events
        WHEN json_array_length(NEW.details, '$.references')>0 BEGIN
        INSERT OR IGNORE INTO links
        SELECT NEW.id, value, NEW.kind='correction' FROM json_each(NEW.details,'$.references');
        END""")
    db.execute("""CREATE TABLE object_blocks(
        hash TEXT NOT NULL, offset INTEGER NOT NULL, digest TEXT NOT NULL,
        PRIMARY KEY(hash,offset)) STRICT, WITHOUT ROWID""")
    for sha, data in db.execute("SELECT hash,data FROM objects"):
        if digest(data) != sha:
            raise ValueError("Cannot migrate a damaged attachment.")
        write_blocks(db, sha, data)
    db.execute("CREATE TABLE aliases(term TEXT PRIMARY KEY, expansion TEXT NOT NULL) STRICT")
    db.execute("""CREATE TABLE closed_errors(
        source TEXT NOT NULL, session TEXT NOT NULL, reason TEXT NOT NULL, closed_at TEXT NOT NULL
    ) STRICT""")
    # Rebuild only the derived text. Never index serialized JSON, IDs or timestamps.
    db.execute("DELETE FROM words")
    db.executemany(
        "INSERT INTO words(rowid,body) VALUES (?,?)",
        ((i, normalize(text)) for i, text in db.execute("SELECT id,content FROM events")),
    )
    db.execute("PRAGMA user_version=2")


def initialize(db: sqlite3.Connection) -> None:
    version = db.execute("PRAGMA user_version").fetchone()[0]
    if version == VERSION:
        return
    if version == 0:
        if (
            db.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone()
            and db.execute("PRAGMA user_version").fetchone()[0] == 0
        ):
            raise ValueError("Refusing to initialize an unrelated database.")
        db.execute("PRAGMA journal_mode=WAL")
    # Another process may have finished the migration while we waited.
    with db:
        db.execute("BEGIN IMMEDIATE")
        version = db.execute("PRAGMA user_version").fetchone()[0]
        if version == 0:
            if db.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone():
                raise ValueError("Refusing to initialize an unrelated database.")
            # executescript implicitly commits pending transactions.
            statement = ""
            for line in VERSION_ONE.splitlines(keepends=True):
                statement += line
                if sqlite3.complete_statement(statement):
                    db.execute(statement)
                    statement = ""
            version = 1
        if version == 1:
            _upgrade(db)
        elif version != VERSION:
            raise ValueError(f"Unsupported ContextLink schema {version}")
