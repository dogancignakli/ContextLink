"""Sample RSS in two separate MCP servers using ps on macOS or Linux."""

import asyncio
import json
import os
import subprocess
import sys
from contextlib import AsyncExitStack
from pathlib import Path
from tempfile import TemporaryDirectory

from mcp import Client, StdioServerParameters

from contextlink.model import DEFAULT_ENCODER, model_dir
from contextlink.store import Store

IDLE_SECONDS = 6


def rss(pids):
    # RSS includes shared pages. It cannot be summed to infer physical memory.
    return [
        round(int(subprocess.check_output(["ps", "-o", "rss=", "-p", str(pid)])) / 1024, 1)
        for pid in pids
    ]


async def query(client):
    reply = await client.call_tool(
        "search", {"query": "reporting access", "mode": "hybrid", "limit": 3}
    )
    assert not reply.is_error and reply.structured_content["mode"] == "hybrid"
    assert len(reply.structured_content["matches"]) == 3


async def measure(home):
    model = os.environ.get("CONTEXTLINK_ENCODER", DEFAULT_ENCODER)
    store = Store(home, "fixture")
    for i in range(12):
        store.record(
            source="fixture",
            session="sample",
            topic="main",
            kind="observation",
            key=f"key-{i}",
            text=f"Access to the reporting service for batch {i}.",
        )
    async with AsyncExitStack() as stack:
        pids = []
        clients = []
        for name in ("codex", "claude"):
            path = home / (name + ".pid")
            server = StdioServerParameters(
                command=sys.executable,
                args=[
                    "-I",
                    str(Path(__file__).resolve()),
                    "--worker",
                    str(path),
                    "--home",
                    str(home),
                    "--space",
                    "fixture",
                    "--encoder",
                    model,
                    "--model-dir",
                    str(model_dir().absolute()),
                    "serve",
                    "--client",
                    name,
                    "--manual-save",
                    "--model-idle-seconds",
                    str(IDLE_SECONDS),
                ],
            )
            c = await stack.enter_async_context(Client(server, read_timeout_seconds=60))
            clients.append(c)
            pids.append(int(path.read_text()))
            assert (await c.call_tool("resume", {})).structured_content["head"] == 12
        result = {"encoder": model, "after_resume_mib": rss(pids), "idle_seconds": IDLE_SECONDS}
        for client in clients:
            for _ in range(3):
                await query(client)
        result["after_search_mib"] = rss(pids)
        await asyncio.sleep(IDLE_SECONDS + 2)
        result["after_idle_mib"] = rss(pids)
        await query(clients[0])
        result["after_reload_one_mib"] = rss(pids)
    return result


if __name__ == "__main__":
    if sys.argv[1:2] == ["--worker"]:
        # Preserve the PID while replacing this helper with the actual CLI.
        Path(sys.argv[2]).write_text(str(os.getpid()))
        os.execv(sys.executable, [sys.executable, "-I", "-m", "contextlink", *sys.argv[3:]])
    with TemporaryDirectory() as folder:
        print(json.dumps(asyncio.run(measure(Path(folder))), indent=2))
