"""Workspace administration, privacy and byte-range regression checks."""

import base64
import errno
import os
import sqlite3
import subprocess
import sys
from contextlib import closing
from importlib.metadata import version

import pytest
from test_capture import claude, codex, write
from test_cli import cli

from contextlink.backup import backup, redact, restore
from contextlink.ranking import aliases
from contextlink.schema import BLOCK_SIZE, VERSION_ONE, digest
from contextlink.store import Store
from contextlink.transcripts import attach_file, capture_error, ingest


def note(s, key, text="example", topic="main", **options):
    return s.record(
        source="test",
        session="a",
        key=key,
        topic=topic,
        text=text,
        kind=options.pop("kind", "decision"),
        **options,
    )["id"]


def test_restore_readonly_snapshot_no_links_and_no_overwrite(tmp_path, monkeypatch):
    s = Store(tmp_path, "test")
    note(s, "a")
    snapshots = tmp_path / "snapshots"
    path = snapshots / "frozen.sqlite3"

    def no_links(*args):
        raise OSError(errno.ENOTSUP, "Links unsupported")

    monkeypatch.setattr(os, "link", no_links)
    backup(tmp_path, "test", path)
    with pytest.raises(FileExistsError):
        backup(tmp_path, "test", path)
    path.chmod(0o400)
    snapshots.chmod(0o500)
    before = path.read_bytes()
    try:
        assert restore(tmp_path, "restored", path)["verified_events"] == 1
        assert list(snapshots.iterdir()) == [path]
        assert path.read_bytes() == before
        with pytest.raises(FileExistsError):
            restore(tmp_path, "restored", path)
    finally:
        snapshots.chmod(0o700)
        path.chmod(0o600)
    copy = Store(tmp_path, "restored")
    assert copy.read(1) == s.read(1)
    assert note(copy, "b") == 2
    with copy.transaction() as db:
        assert db.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    (snapshots / "frozen.sqlite3-wal").touch()
    with pytest.raises(ValueError, match="standalone"):
        restore(tmp_path, "unsafe", path)


def test_linkless_copy_cleans_up_failed_write(tmp_path, monkeypatch):
    import shutil

    def fail(*_):
        raise OSError(errno.ENOSYS, "Unavailable")

    note(Store(tmp_path, "test"), "a")
    monkeypatch.setattr(os, "link", fail)
    monkeypatch.setattr(shutil, "copyfileobj", fail)
    path = tmp_path / "snapshot"
    with pytest.raises(OSError):
        backup(tmp_path, "test", path)
    assert not path.exists()


def test_read_only_store_never_upgrades_or_writes(tmp_path):
    path = tmp_path / "old.sqlite3"
    with closing(sqlite3.connect(path)) as db:
        db.executescript(VERSION_ONE)
    original = path.read_bytes()
    with pytest.raises(ValueError, match="write access"):
        Store(tmp_path, "old", read_only=True)
    assert path.read_bytes() == original
    note(Store(tmp_path, "old"), "a")
    s = Store(tmp_path, "old", read_only=True)
    assert s.resume()["head"] == 1
    with pytest.raises(sqlite3.OperationalError, match="readonly"):
        note(s, "b")
    assert s.verify()["verified_events"] == 1


def test_verified_ranges_only_read_requested_blocks(tmp_path, monkeypatch):
    s = Store(tmp_path, "files")
    file = tmp_path / "large.bin"
    data = bytes(range(256)) * 900
    file.write_bytes(data)
    sha = attach_file(s, file, "large", "main")["files"][0]["sha256"]
    monkeypatch.setattr(s, "blob", lambda _: pytest.fail("whole-object read"))
    offset = BLOCK_SIZE - 4
    part = s.attachment(sha, offset, BLOCK_SIZE + 5)
    assert base64.b64decode(part["base64"]) == data[offset : 2 * BLOCK_SIZE + 1]
    assert part["next_offset"] == 2 * BLOCK_SIZE + 1
    assert s.attachment(sha, len(data))["base64"] == ""
    with s.transaction(write=True) as db:
        db.execute("UPDATE objects SET data=?", (b"z" + data[1:],))
    # Untouched blocks remain independently readable. A full check detects the damage.
    assert s.attachment(sha, BLOCK_SIZE)["offset"] == BLOCK_SIZE
    with pytest.raises(ValueError, match="Damaged"):
        s.attachment(sha, 0, 1)
    with pytest.raises(ValueError, match="damaged"):
        s.verify()


def test_cli_navigation_alias_scope_and_limits(tmp_path):
    s = Store(tmp_path / "local", "lab")
    note(s, "k" * 200, "first record")
    note(s, "2", "other", topic="review")
    note(s, "3", "adjustment", kind="correction", references=[1, 1])
    assert s.search("first")["matches"][0]["corrections"] == [3]
    with pytest.raises(ValueError, match="key"):
        note(s, "k" * 201)
    home = s.path.parent
    (home / "foreign.sqlite3").write_bytes(b"unrelated")
    (home / "copy.sqlite3").symlink_to(s.path)
    assert cli(tmp_path, "spaces") == {"spaces": ["lab"]}
    assert [x["topic"] for x in cli(tmp_path, "topics")["topics"]] == ["main", "review"]
    assert cli(tmp_path, "history", "--limit", "1")["next_after"] == 1
    assert cli(tmp_path, "history", "--after", "1", "--topic", "review")["events"][0]["id"] == 2
    assert cli(tmp_path, "read-event", "1", "--offset", "6")["text"] == "record"
    assert cli(tmp_path, "read_event", "1")["corrections"] == [3]
    assert cli(tmp_path, "resume", "--reference", "1")["pending_corrections"] == [3]
    assert cli(tmp_path, "alias", "set", "AB", "first record")["aliases"] == {"ab": "first record"}
    assert cli(tmp_path, "alias", "list")["aliases"] == {"ab": "first record"}
    assert cli(tmp_path, "alias", "remove", "ab")["aliases"] == {}
    assert (
        subprocess.check_output(
            [sys.executable, "-I", "-m", "contextlink", "--version"], text=True
        ).strip()
        == f"contextlink {version('contextlink')}"
    )


def test_strict_policy_vs_acknowledged_errors_and_intentional_exclusions(tmp_path):
    s = Store(tmp_path / "local", "lab")
    capture_error(s, "codex", "ended", "Check session.")
    capture_error(s, "claude", "ended", "Check session.")
    args = ("capture-errors", "--acknowledge", "--client", "codex", "--session", "ended")
    assert "Known exclusions" in cli(tmp_path, "verify", "--strict", ok=False)
    assert "--client" in cli(tmp_path, "capture-errors", "--acknowledge", ok=False)
    status = cli(tmp_path, *args)
    assert [e["source"] for e in status["open"]] == ["claude"]
    assert status["acknowledged"][0]["closed_at"]
    assert "No open" in cli(tmp_path, *args, ok=False)
    cli(tmp_path, *args[:3], "claude", *args[4:])
    assert not s.resume()["capture"]["space_errors"]
    assert cli(tmp_path, "verify", "--strict")["acknowledged_errors"] == 2
    path = tmp_path / "file.jsonl"
    write(
        path,
        codex("user", "Hello"),
        {"type": "response_item", "payload": {"type": "function_call"}},
    )
    ingest(s, path, "codex", "tools")
    assert cli(tmp_path, "verify")["skipped_tool_records"] == 1
    assert "Known exclusions" in cli(tmp_path, "verify", "--strict", ok=False)
    assert cli(tmp_path, "backup", tmp_path / "safe.db")["verified_events"] == 1


def test_redaction_rebuilds_clean_pages_and_preserves_original(tmp_path):
    home = tmp_path / "local"
    s = Store(home, "lab")
    secret = "private-value-486214"
    payload = secret.encode()
    file = tmp_path / "secret.bin"
    file.write_bytes(payload)
    note(s, "keep", "retain")
    attach_file(s, file, "a", "main")
    attach_file(s, file, "b", "other")
    note(s, "dependent", secret, references=[2])
    note(s, "summary", secret, kind="handoff", references=[4], previous=4)
    note(s, "keep2", "independent")
    aliases(s, "set", "local", secret)
    assert (
        cli(tmp_path, "read-attachment", digest(payload))["base64"]
        == base64.b64encode(payload).decode()
    )
    result = cli(tmp_path, "redact", "--event", "2", "--to", "clean")
    assert result["redacted_ids"] == [2, 3, 4, 5]
    assert result["verified_events"] == 6 and result["verified_files"] == 0
    clean = Store(home, "clean")
    assert not clean.search("private")["matches"]
    assert clean.resume()["capture"]["redacted_events"] == 3
    assert clean.read(6) == s.read(6)
    assert aliases(clean, "list")["aliases"] == {}
    assert payload not in clean.path.read_bytes()
    assert s.blob(digest(payload)) == payload and s.read(5)["text"] == secret
    assert "Known exclusions" in cli(tmp_path, "verify", "--strict", space="clean", ok=False)
    with pytest.raises(FileExistsError):
        redact(s, "clean", [1])
    with pytest.raises(ValueError, match="existing"):
        redact(s, "invalid", [100])
    assert not (home / "invalid.sqlite3").exists()


def test_redact_import_removes_whole_source_line_and_keeps_cursor(tmp_path):
    s = Store(tmp_path, "source")
    path = tmp_path / "log.jsonl"
    write(
        path,
        claude("user", [{"type": "text", "text": "secret"}, {"type": "text", "text": "extra"}]),
        claude("assistant", "stay"),
    )
    ingest(s, path, "claude", "session")
    assert redact(s, "clean", [1])["redacted_ids"] == [1, 2]
    clean = Store(tmp_path, "clean")
    write(path, claude("user", "new"), append=True)
    assert ingest(clean, path, "claude", "session")["new_events"] == 1
    assert clean.read(4)["text"] == "new"
    assert not clean.search("extra")["matches"]
    assert clean.verify()["verified_events"] == 4
