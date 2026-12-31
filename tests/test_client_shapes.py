"""Reduced envelopes from synthetic local CLI exchanges, with fresh fixture values.

Codex CLI 0.180.0 and Claude Code 2.1.358 wrote the source logs using empty
profiles and fixed loopback API responses. Keep the order, role and content
shapes. Never check in actual transcripts, project paths or client instructions.
"""

import json

import pytest

from contextlink.store import Store
from contextlink.transcripts import audit, ingest

PROMPT = "Synthetic ContextLink input 537."
REPLY = "Synthetic ContextLink reply 537."


def codex_records(root):
    def message(role, text):
        kind = "output_text" if role == "assistant" else "input_text"
        return {
            "type": "response_item",
            "payload": {
                "type": "message",
                "role": role,
                "id": f"msg-{role}",
                "content": [{"type": kind, "text": text}],
            },
        }

    def event(name):
        return {"type": "event_msg", "payload": {"type": name}}

    return [
        {"type": "session_meta", "payload": {"id": "test", "cwd": root}},
        event("task_started"),
        message("developer", "Synthetic setup"),
        message("user", "<environment_context>test</environment_context>"),
        {"type": "world_state"},
        {"type": "turn_context"},
        event("thread_settings_applied"),
        message("user", PROMPT),
        event("item_completed"),
        event("item_completed"),
        message("assistant", REPLY),
        event("token_count"),
        event("task_complete"),
    ]


def claude_records(root):
    metadata = {"sessionId": "test", "cwd": root, "isSidechain": False}
    return [
        {"type": "atis-latch"},
        {"type": "api-request-route"},
        {"type": "queue-operation"},
        {"type": "queue-operation"},
        metadata
        | {"type": "user", "uuid": "first", "message": {"role": "user", "content": PROMPT}},
        {"type": "api-request-shape"},
        {"type": "api-request"},
        {"type": "attachment"},
        {"type": "attachment"},
        metadata
        | {
            "type": "assistant",
            "uuid": "second",
            "parentUuid": "first",
            "message": {
                "type": "message",
                "role": "assistant",
                "id": "msg",
                "content": [{"type": "text", "text": REPLY}],
            },
        },
        {"type": "last-prompt"},
        {"type": "api-request-route"},
        {"type": "cost-state"},
    ]


@pytest.mark.parametrize(
    ("client", "records"), [("codex", codex_records), ("claude", claude_records)]
)
def test_client_envelopes_and_metadata_do_not_duplicate_content(tmp_path, client, records):
    path = tmp_path / "test.jsonl"
    path.write_text("".join(json.dumps(row) + "\n" for row in records(str(tmp_path))))
    store = Store(tmp_path, "demo")
    first = ingest(store, path, client, "test", live=True, project=tmp_path)
    assert first["new_events"] == 2 and first["missing_parts"] == 0
    assert ingest(store, path, client, "test", live=True, project=tmp_path)["new_events"] == 0
    assert audit(store, path, client, "test")["matched_events"] == 2
    assert [e["text"] for e in store.history()["events"]] == [PROMPT, REPLY]
    for metadata in ("references", "line", "2026", "test"):
        assert not store.search(metadata)["matches"]
