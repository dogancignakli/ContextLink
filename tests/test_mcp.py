import asyncio
import base64
import os
import sys

import pytest
from mcp import Client, StdioServerParameters

from contextlink.model import DEFAULT_ENCODER, model_dir
from contextlink.store import Store
from contextlink.transcripts import attach_file


def start(home, client, space="demo", read_only=False, model_directory=None, *, manual_save=False):
    args = [
        "-I",
        "-m",
        "contextlink",
        "--space",
        space,
        "--home",
        str(home),
        "--model-dir",
        str(model_directory or home / "no-model"),
        "--encoder",
        os.getenv("CONTEXTLINK_ENCODER", DEFAULT_ENCODER),
        "serve",
        "--client",
        client,
    ]
    if read_only:
        args.append("--read-only")
    if manual_save:
        args.append("--manual-save")
    return Client(StdioServerParameters(command=sys.executable, args=args), read_timeout_seconds=10)


async def call(client, name, **kwargs):
    result = await client.call_tool(name, kwargs)
    assert not result.is_error, result.content
    return result.structured_content


def test_manual_save_instructions_and_explicit_handoff(tmp_path):
    async def run():
        async with start(tmp_path, "codex", manual_save=True) as writer:
            rule = "current user explicitly requests"
            assert rule in writer.instructions
            assert "Before yielding" not in writer.instructions
            tools = {t.name: t for t in (await writer.list_tools()).tools}
            for name in ("remember", "save_handoff"):
                assert rule in tools[name].description
                assert tools[name].annotations.read_only_hint is False
            assert "unique key" in tools["remember"].description
            assert "latest topic head" in tools["save_handoff"].description
            assert (await call(writer, "resume"))["head"] == 0
            assert (await call(writer, "history"))["events"] == []
            note = await call(writer, "remember", key="note", text="Wait for the review.")
            handoff = await call(
                writer,
                "save_handoff",
                key="next",
                text="Review pending.",
                expected_head=note["id"],
                references=[note["id"]],
            )
        async with start(tmp_path, "claude", manual_save=True) as reader:
            assert rule in reader.instructions
            state = await call(reader, "resume")
            assert state["head"] == state["handoff"]["id"] == handoff["id"]
            assert state["handoff"]["references"] == [note["id"]]
            assert len((await call(reader, "history"))["events"]) == 2

    asyncio.run(run())


def test_two_way_handoff(tmp_path):
    async def run():
        async with start(tmp_path, "codex") as a, start(tmp_path, "claude") as b:
            assert "Before yielding" in a.instructions
            assert "current user explicitly requests" not in a.instructions
            assert {t.name for t in (await a.list_tools()).tools} == {
                "resume",
                "topics",
                "history",
                "search",
                "read_event",
                "read_attachment",
                "view_image",
                "remember",
                "save_handoff",
            }
            note = await call(
                a,
                "remember",
                key="run-1",
                text="İlk ölçüm ışık nedeniyle geçersiz.",
                kind="observation",
            )
            args = dict(
                key="summary-1",
                expected_head=note["id"],
                text="Ölçümü tekrarla.",
                references=[note["id"]],
            )
            first = await call(a, "save_handoff", **args)
            assert (await call(a, "save_handoff", **args))["duplicate"]
            state = await call(b, "resume")
            assert first["id"] == state["head"] == state["handoff"]["id"]
            assert state["handoff"]["source"] == "codex"
            assert (await call(b, "read_event", event_id=note["id"]))["text"].startswith("İlk")
            hit = await call(b, "search", query="isik")
            assert hit["matches"][0]["id"] == note["id"]
            assert hit["mode"] == "lexical" and hit["fallback_reason"]
            error = await b.call_tool("search", {"query": "isik", "mode": "semantic"})
            assert error.is_error and "model fetch" in error.content[0].text
            rejected = await b.call_tool(
                "save_handoff", {"key": "stale", "expected_head": 0, "text": "stale"}
            )
            assert rejected.is_error and "Stale handoff" in rejected.content[0].text
            second = await call(
                b,
                "save_handoff",
                key="summary-2",
                expected_head=first["id"],
                text="İkinci ölçüm bekleniyor.",
            )
            delta = await call(a, "history", after=first["id"])
            assert [e["source"] for e in delta["events"]] == ["claude"]
            assert (await call(a, "resume"))["head"] == second["id"]
        async with start(tmp_path, "reader", read_only=True) as c:
            assert "Before yielding" not in c.instructions
            assert not {t.name for t in (await c.list_tools()).tools} & {"remember", "save_handoff"}
            assert (await call(c, "topics"))["topics"][0]["head"] == second["id"]
            assert (await call(c, "resume"))["handoff"]["source"] == "claude"

    asyncio.run(run())


def test_attachment_and_space_isolation_across_stdio(tmp_path):
    png = base64.b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+c4ZkAAAAASUVORK5CYII="
    )
    file = tmp_path / "demo.png"
    file.write_bytes(png)
    sha = attach_file(Store(tmp_path, "demo"), file, "file-1", "main")["files"][0]["sha256"]

    async def run():
        async with start(tmp_path, "one") as a, start(tmp_path, "other", space="another") as b:
            data = await call(a, "read_attachment", sha256=sha)
            assert base64.b64decode(data["base64"]) == png
            response = await a.call_tool("view_image", {"sha256": sha})
            assert not response.is_error
            assert (
                response.content[0].type == "image"
                and base64.b64decode(response.content[0].data) == png
            )
            assert (await call(b, "history"))["events"] == []
            assert (await b.call_tool("read_attachment", {"sha256": sha})).is_error

    asyncio.run(run())


@pytest.mark.skipif(os.environ.get("CONTEXTLINK_TEST_MODEL") != "1", reason="requires local model")
def test_two_real_stdio_processes_search_new_notes_and_corrections(tmp_path):
    async def demo():
        async with (
            start(tmp_path, "claude", model_directory=model_dir()) as a,
            start(tmp_path, "codex", model_directory=model_dir()) as b,
        ):
            original = await call(
                a,
                "remember",
                key="offline",
                text="Çevrimdışı erişim için raporları tek bir HTML dosyasında sakladık.",
            )
            await call(a, "remember", key="extra", text="Ofisin dış duvarı mavi olacak.")
            q = "İnternet olmadan raporları nasıl açabilirim?"
            assert not (await call(b, "search", query=q, mode="lexical"))["matches"]
            result = await call(b, "search", query=q, explain=True)
            assert result["mode"] == "hybrid" and result["matches"][0]["id"] == original["id"]
            assert result["matches"][0]["source"] == "claude"
            assert result["matches"][0]["ranking"]["semantic_rank"] == 1
            change = await call(
                b,
                "remember",
                key="update",
                kind="correction",
                references=[original["id"]],
                text="Düzeltme, raporu PDF olarak kaydettik.",
            )
            result = await call(a, "search", query="HTML")
            assert result["matches"][0]["id"] == change["id"]
            assert result["matches"][0]["source"] == "codex"
            assert (await call(a, "read_event", event_id=original["id"]))["corrections"] == [
                change["id"]
            ]
        async with start(tmp_path, "reader", read_only=True, model_directory=model_dir()) as c:
            result = await call(c, "search", query="HTML", limit=1)
            assert result["mode"] == "hybrid" and result["matches"][0]["id"] == change["id"]

    asyncio.run(demo())
