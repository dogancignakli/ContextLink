import base64
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from contextlink.backup import backup, restore
from contextlink.store import Conflict, Store
from contextlink.transcripts import attach_file


@pytest.fixture
def db(tmp_path):
    return Store(tmp_path, "first")


def record(db, key, text, *, topic="main", kind="observation", source="alpha", **kwargs):
    return db.record(
        source=source, session="s", key=key, text=text, topic=topic, kind=kind, **kwargs
    )


def test_retry_cannot_replace_content_or_forge_provenance(db):
    first = record(db, "a", "Başladım")
    assert record(db, "a", "Başladım") == {"id": first["id"], "duplicate": True}
    with pytest.raises(Conflict):
        record(db, "a", "Değişti")
    with pytest.raises(Conflict):
        record(db, "a", "Başladım", topic="other")
    with pytest.raises(ValueError):
        record(db, "b", "forged", kind="user")
    assert record(db, "a", "Başladım", source="beta")["id"] != first["id"]
    with db.transaction(write=True) as conn, pytest.raises(sqlite3.IntegrityError):
        conn.execute("UPDATE events SET content='overwrite'")
    assert db.read(first["id"])["text"] == "Başladım"


def test_stale_handoff_retry_and_independent_topics(db):
    one = record(db, "k", "One", kind="handoff", previous=0)
    record(db, "x", "Other", topic="docs", kind="handoff", previous=0)
    two = record(db, "l", "Two", kind="handoff", previous=one["id"], references=[one["id"]])
    assert record(db, "k", "One", kind="handoff", previous=0)["duplicate"]
    with pytest.raises(Conflict):
        record(db, "m", "Overwrite", kind="handoff", previous=one["id"])
    assert db.resume()["head"] == two["id"]
    assert db.resume("docs")["handoff"]["text"] == "Other"
    assert db.read(two["id"])["details"]["previous"] == one["id"]


def test_concurrent_checkpoints_and_concurrent_first_open(tmp_path):
    gate = threading.Barrier(6)

    def contender(i):
        gate.wait(timeout=5)
        store = Store(tmp_path, "race")
        try:
            return record(store, str(i), f"item {i}", kind="handoff", previous=0)
        except Conflict:
            return None

    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(contender, range(6)))
    assert sum(bool(r) for r in results) == 1
    assert Store(tmp_path, "race").verify()["verified_events"] == 1


def test_truncation_is_explicit_and_every_character_retrievable(db):
    content = "🔒Işık, e\u0301, 你好.\n" * 3300
    seq = record(db, "1", content)["id"]
    assert db.history()["events"][0]["truncated"]
    offset = 0
    result = ""
    while offset is not None:
        chunk = db.read(seq, offset=offset, limit=1337)
        result += chunk["text"]
        offset = chunk["next_offset"]
    assert result == content
    assert db.search("isik")["matches"][0]["id"] == seq
    assert db.search("ışık")["matches"][0]["id"] == seq
    assert db.search("word OR *")["matches"] == []
    with pytest.raises(ValueError):
        db.search("!!!")
    with pytest.raises(ValueError):
        db.read(seq, -1)


def test_pagination_and_corrections_link_to_original(db):
    ids = [record(db, str(i), f"olay {i}")["id"] for i in range(13)]
    with pytest.raises(ValueError):
        record(db, "bad", "correct", kind="correction")
    with pytest.raises(ValueError):
        record(db, "bad", "correct", kind="correction", references=[1000])
    change = record(db, "fix", "Yeniden bak", kind="correction", references=[ids[0]])
    assert db.read(ids[0])["corrections"] == [change["id"]]
    assert db.resume(limit=1)["earlier_omitted"] == 13
    offset = 0
    found = []
    while offset is not None:
        page = db.history(after=offset, limit=4)
        found.extend(e["id"] for e in page["events"])
        offset = page["next_after"]
    assert found == ids + [change["id"]]
    assert db.search("olay", limit=3)["next_offset"] == 3
    assert db.search("olay", limit=3, offset=12)["next_offset"] is None


@pytest.mark.parametrize("space", ["", "../escape", "foo/bar", "UpperCase", "..", "şube", "a" * 64])
def test_reject_invalid_space(tmp_path, space):
    with pytest.raises(ValueError):
        Store(tmp_path, space)


def test_binary_data_is_deduplicated_and_space_scoped(db, tmp_path):
    file = tmp_path / "document.dat"
    raw = bytes(range(256)) * 249
    file.write_bytes(raw)
    sha = attach_file(db, file, "one", "main")["files"][0]["sha256"]
    attach_file(db, file, "two", "main")
    file.unlink()
    assert db.verify()["verified_files"] == 1
    position = 0
    out = bytearray()
    while position is not None:
        chunk = db.attachment(sha, position, 4111)
        out.extend(base64.b64decode(chunk["base64"]))
        position = chunk["next_offset"]
    assert out == raw
    other = Store(tmp_path, "other")
    assert other.resume()["head"] == 0
    with pytest.raises(ValueError):
        other.blob(sha)


def test_verified_online_backup_never_clobbers_and_detects_damage(db, tmp_path):
    data = tmp_path / "demo.txt"
    data.write_bytes(b"important")
    sha = attach_file(db, data, "test", "main")["files"][0]["sha256"]
    snap = tmp_path / "backup.db"
    with db.transaction() as connection:
        connection.execute("SELECT * FROM events").fetchall()
        assert backup(tmp_path, "first", snap)["verified_files"] == 1
    with pytest.raises(FileExistsError):
        backup(tmp_path, "first", snap)
    with pytest.raises(FileExistsError):
        restore(tmp_path, "first", snap)
    restore(tmp_path, "recovered", snap)
    assert Store(tmp_path, "recovered").blob(sha) == data.read_bytes()
    with db.transaction(write=True) as conn:
        conn.execute("UPDATE objects SET data=?", (b"corrupted",))
    with pytest.raises(ValueError):
        db.verify()
    with pytest.raises(ValueError):
        backup(tmp_path, "first", tmp_path / "bad.snapshot")
    assert not (tmp_path / "bad.snapshot").exists()
    with pytest.raises(ValueError):
        db.blob(sha)


def test_intervening_correction_cannot_be_buried_by_a_stale_summary(db):
    old = record(db, "first", "Draft designs ready", kind="handoff", previous=0)["id"]
    edit = record(
        db, "other", "Second design rejected", source="beta", kind="correction", references=[old]
    )["id"]
    with pytest.raises(Conflict):
        record(db, "stale", "Implement both designs", kind="handoff", previous=old)
    with pytest.raises(Conflict, match="Review corrections"):
        record(db, "final", "Only first design", kind="handoff", previous=edit)
    updated = record(
        db, "final", "Only first design", kind="handoff", previous=edit, reviewed_corrections=[edit]
    )["id"]
    assert db.resume()["handoff_id"] == updated
    assert db.resume()["recent_notes"][0]["id"] == edit
    assert db.history(kind="correction")["events"][0]["id"] == edit


def test_process_exit_before_commit_rolls_back_event_and_search_index(db, tmp_path):
    import subprocess
    import sys

    record(db, "before", "persisted")
    worker = """import os,sys
from pathlib import Path
from contextlink.store import Store
store=Store(Path(sys.argv[1]),'first')
with store.transaction(write=True) as conn:
    store.append(conn,source='synthetic',session='test',key='interrupted',topic='main',
        kind='observation',content='interrupted',details={})
    os._exit(73)
"""
    result = subprocess.run(
        [sys.executable, "-I", "-c", worker, str(tmp_path)], cwd=tmp_path, timeout=10
    )
    assert result.returncode == 73
    recovered = Store(tmp_path, "first")
    assert recovered.verify()["verified_events"] == 1
    assert not recovered.search("interrupted")["matches"]
    assert recovered.read(1)["text"] == "persisted"
