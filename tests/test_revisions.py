"""Revision guards must cover evidence outside the destination topic."""

import asyncio
import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing

import pytest
from test_mcp import call, start

from contextlink.schema import VERSION, VERSION_ONE, digest
from contextlink.store import Conflict, Store, event_hash


def write(s, key, refs=None, kind="decision", topic="source", **kwargs):
    return s.record(
        source="assistant",
        session="s",
        key=key,
        text=key,
        topic=topic,
        kind=kind,
        references=refs,
        **kwargs,
    )["id"]


def test_interleaved_clients_cannot_hide_chain_even_when_destination_changes(tmp_path):
    async def run():
        async with (
            start(tmp_path, "codex", manual_save=True) as a,
            start(tmp_path, "claude", manual_save=True) as b,
        ):
            await call(b, "remember", key="source", text="Tuesday", topic="schedule")
            await call(
                a, "save_handoff", key="one", text="Tuesday", references=[1], expected_head=0
            )
            await call(
                b,
                "remember",
                key="fix",
                topic="schedule",
                text="Thursday",
                kind="correction",
                references=[1, 1],
            )
            assert (await call(a, "resume"))["pending_corrections"] == [3]
            assert (await call(a, "read_event", event_id=1))["corrections"] == [3]
            await call(a, "remember", key="unrelated", text="Updated cover")
            await call(
                b,
                "remember",
                key="fix2",
                topic="schedule",
                text="Friday",
                kind="correction",
                references=[3],
            )
            state = await call(a, "resume")
            assert state["head"] == 4 and state["pending_corrections"] == [3, 5]
            args = dict(key="two", text="Friday", expected_head=4)
            for extra in ({}, {"references": [1]}, {"reviewed_corrections": [3]}):
                rejected = await a.call_tool("save_handoff", args | extra)
                assert rejected.is_error and "Review corrections" in rejected.content[0].text
            ok = args | dict(references=[1], reviewed_corrections=[3, 5])
            assert (await call(a, "save_handoff", **ok))["id"] == 6
            assert (await call(a, "resume"))["pending_corrections"] == []
            await call(
                b,
                "remember",
                key="more",
                topic="schedule",
                text="Tuesday again",
                kind="correction",
                references=[1],
            )
            assert (await call(a, "save_handoff", **ok))["duplicate"]
            assert (await call(a, "resume"))["pending_corrections"] == [7]

    asyncio.run(run())


@pytest.mark.parametrize("existing", [False, True])
def test_first_time_source_needs_review_even_if_older_than_summary(tmp_path, existing):
    s = Store(tmp_path, "demo")
    write(s, "origin")
    write(s, "fix", [1], "correction")
    head = write(s, "previous", [], "handoff", "dest", previous=0) if existing else 0
    assert s.resume("dest", references=[1])["pending_corrections"] == [2]
    with pytest.raises(Conflict):
        write(s, "attempt", [1], "handoff", "dest", previous=head)
    write(s, "attempt", [1, 2], "handoff", "dest", previous=head)
    assert not s.resume("dest")["pending_corrections"]


def test_review_ids_have_a_separate_budget(tmp_path):
    s = Store(tmp_path, "demo")
    write(s, "a" * 200)
    write(s, "old", [1], "handoff", "dest", previous=0)
    fixes = [write(s, f"fix{i}", [1], "correction") for i in range(51)]
    assert s.resume("dest")["pending_corrections"] == fixes
    with pytest.raises(Conflict):
        write(s, "new", [1], "handoff", "dest", previous=2, reviewed_corrections=fixes[:-1])
    write(s, "new", [1], "handoff", "dest", previous=2, reviewed_corrections=fixes)
    assert not s.resume("dest")["pending_corrections"]
    assert s.verify()["verified_events"] == 54


def test_upgrade_preserves_v1_digests_and_surfaces_legacy_links(tmp_path):
    path = tmp_path / "demo.sqlite3"
    with closing(sqlite3.connect(path)) as db, db:
        db.executescript(VERSION_ONE)
        for i, (kind, topic, refs) in enumerate(
            [("decision", "a", []), ("correction", "b", [1, 1]), ("handoff", "a", [1])], 1
        ):
            details = {"references": refs}
            if i == 3:
                details["previous"] = 1
            fields = (
                "client",
                "s",
                f"note:{i}",
                topic,
                kind,
                f"record {i}",
                json.dumps(details, sort_keys=True, separators=(",", ":")),
            )
            db.execute(
                "INSERT INTO events VALUES (?,?,?,?,?,?,?,?,?,?)",
                (i, *fields, event_hash(*fields), "old"),
            )
            db.execute("INSERT INTO words VALUES (?)", (str(details),))
        data = b"old file"
        db.execute("INSERT INTO objects VALUES (?,?)", (digest(data), data))
    with ThreadPoolExecutor(4) as pool:
        stores = list(pool.map(lambda _: Store(tmp_path, "demo"), range(4)))
    s = stores[0]
    assert s.resume("a")["pending_corrections"] == [2]
    assert s.search("record", topic="a")["matches"][-1]["corrections"] == [2]
    assert not s.search("references")["matches"]
    assert s.attachment(digest(data))["size"] == len(data)
    assert s.verify()["verified_events"] == 3
    assert s.record(
        source="client",
        session="s",
        key="2",
        topic="b",
        kind="correction",
        text="record 2",
        references=[1, 1],
    )["duplicate"]
    assert s.record(
        source="client",
        session="s",
        key="3",
        topic="a",
        kind="handoff",
        text="record 3",
        references=[1],
        previous=1,
    )["duplicate"]
    with s.transaction() as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == VERSION


def test_upgrade_rolls_back_on_damaged_objects_and_rejects_future_versions(tmp_path):
    with closing(sqlite3.connect(tmp_path / "lab.sqlite3")) as db, db:
        db.executescript(VERSION_ONE)
        db.execute("INSERT INTO objects VALUES ('bad',X'0011')")
    with pytest.raises(ValueError, match="damaged"):
        Store(tmp_path, "lab")
    with closing(sqlite3.connect(tmp_path / "lab.sqlite3")) as db, db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == 1
        assert not db.execute("SELECT name FROM sqlite_master WHERE name='links'").fetchone()
        db.execute("PRAGMA user_version=99")
    with pytest.raises(ValueError, match="schema 99"):
        Store(tmp_path, "lab")


def test_joined_correction_branches_require_review_of_previously_unrelated_sources(tmp_path):
    s = Store(tmp_path, "demo")
    write(s, "first")
    write(s, "separate")
    write(s, "earlier", [2], "correction")
    write(s, "checkpoint", [1], "handoff", "dest", previous=0)
    assert not s.resume("dest")["pending_corrections"]
    write(s, "joined", [1, 2], "correction")
    assert s.resume("dest")["pending_corrections"] == [3, 5]
    with pytest.raises(Conflict):
        write(s, "incomplete", [1, 5], "handoff", "dest", previous=4)
    write(s, "reviewed", [1], "handoff", "dest", previous=4, reviewed_corrections=[3, 5])
    assert not s.resume("dest")["pending_corrections"]
