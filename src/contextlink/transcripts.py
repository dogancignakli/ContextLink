"""Allowlisted public message formats. Raw sessions are never copied wholesale."""

from __future__ import annotations

import base64
import binascii
import json
import mimetypes
import re
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path

from .store import MAX_BLOB, Json, Store, digest, encoded, identifier


@dataclass
class Part:
    kind: str
    text: str
    details: Json = field(default_factory=dict)
    objects: dict[str, bytes] = field(default_factory=dict)


def attachment(name: str, mime: str, data: bytes) -> Part:
    if len(data) > MAX_BLOB:
        raise ValueError("Attachment exceeds 32 MiB.")
    sha = digest(data)
    meta = {"name": name, "mime": mime, "sha256": sha, "size": len(data)}
    return Part("attachment", name, {"files": [meta]}, {sha: data})


def attach_file(store: Store, path: Path, key: str, topic: str) -> Json:
    if not path.is_file() or path.stat().st_size > MAX_BLOB:
        raise ValueError("Select a regular file up to 32 MiB.")
    part = attachment(
        path.name,
        mimetypes.guess_type(path.name)[0] or "application/octet-stream",
        path.read_bytes(),
    )
    with store.transaction(write=True) as db:
        result = store.append(
            db,
            source="local",
            session="attachments",
            key=identifier(key, "key"),
            topic=topic,
            kind=part.kind,
            content=part.text,
            details=part.details,
            objects=part.objects,
        )
    return result | part.details


def missing(reason: str, reference: str | None = None) -> Part:
    part = Part("gap", reason, {"missing": True})
    if isinstance(reference, str) and not reference.startswith("data:"):
        part.details["reference"] = reference
    return part


def inline_file(item: Json) -> Part:
    url = item.get("image_url") or item.get("file_data")
    source = item.get("source") or {}
    if isinstance(url, str) and url.startswith("data:") and ";base64," in url:
        mime, data = url[5:].split(";base64,", 1)
    elif isinstance(source, dict) and source.get("type") == "base64":
        data, mime = source.get("data"), source.get("media_type")
    else:
        reference = url or item.get("file_id") or item.get("filename")
        if not reference and isinstance(source, dict):
            reference = source.get("url") or source.get("file_id")
        return missing(
            "Reference only. No embedded bytes. Archive the original with attach.", reference
        )
    if (
        not isinstance(mime, str)
        or not isinstance(data, str)
        or not re.fullmatch(r"[\w.+-]+/[\w.+-]+", mime)
    ):
        return missing("Invalid inline attachment.")
    if len(data) > (MAX_BLOB + 2) // 3 * 4:
        return missing("Inline attachment exceeds 32 MiB.")
    try:
        raw = base64.b64decode(data, validate=True)
    except (binascii.Error, ValueError):
        return missing("Invalid base64 attachment.")
    if not raw or len(raw) > MAX_BLOB:
        return missing("Empty or oversized attachment.")
    name = Path(
        item.get("filename") or "embedded" + (mimetypes.guess_extension(mime) or ".bin")
    ).name
    return attachment(name, mime, raw)


def blocks(role: str, content: object, include_tools: bool) -> tuple[list[Part], int]:
    items = [content] if not isinstance(content, list) else content
    parts = []
    skipped = 0
    for item in items:
        if isinstance(item, str):
            item = {"type": "text", "text": item}
        if not isinstance(item, dict):
            parts.append(missing("Invalid message block."))
            continue
        kind = item.get("type")
        if kind in {"thinking", "redacted_thinking", "reasoning", "signature"}:
            continue
        if kind in {"input_text", "output_text", "text"} and isinstance(item.get("text"), str):
            text = item["text"]
            if role == "user" and text.lstrip().startswith(
                (
                    "<environment_context>",
                    "<system-reminder>",
                    "<permissions instructions>",
                    "# AGENTS.md instructions for ",
                    "<skill>",
                    "<instructions>",
                )
            ):
                continue
            parts.append(Part(role, text))
        elif kind in {"image", "input_image", "document", "input_file"}:
            parts.append(inline_file(item))
        elif kind in {"tool_use", "tool_result"}:
            if not include_tools:
                skipped += 1
                continue
            if kind == "tool_use":
                parts.append(
                    Part(
                        "tool_call",
                        encoded(item.get("input")),
                        {"name": item.get("name"), "call_id": item.get("id")},
                    )
                )
            else:
                nested, ignored = blocks("tool_result", item.get("content", ""), False)
                skipped += ignored
                for part in nested:
                    part.details.update(
                        call_id=item.get("tool_use_id"), failed=bool(item.get("is_error"))
                    )
                parts.extend(nested)
        else:
            parts.append(missing("Unsupported visible message block. Review the source."))
    return parts, skipped


def decode(client: str, record: Json, include_tools: bool) -> tuple[list[Part], int]:
    if client == "codex":
        # event_msg may duplicate messages. Never import developer, system or reasoning items.
        if record.get("type") != "response_item":
            return [], 0
        msg = record.get("payload", {})
        kind = msg.get("type")
        if kind in (
            "function_call",
            "function_call_output",
            "custom_tool_call",
            "custom_tool_call_output",
        ):
            if not include_tools:
                return [], 1
            result = kind.endswith("_output")
            data = msg.get("output") if result else msg.get("arguments", msg.get("input"))
            if result and isinstance(data, list) and data:
                parts, ignored = blocks("tool_result", data, False)
                for part in parts:
                    part.details["call_id"] = msg.get("call_id")
                return parts, ignored
            part = Part(
                "tool_result" if result else "tool_call",
                data if isinstance(data, str) else encoded(data),
                {"call_id": msg.get("call_id"), "name": msg.get("name")},
            )
            return [part], 0
        if kind != "message":
            return [], 0
        msg_id = msg.get("id")
    elif client == "claude":
        if record.get("type") not in ("assistant", "user") or record.get("isMeta"):
            return [], 0
        msg = record.get("message", {})
        msg_id = record.get("uuid")
    else:
        raise ValueError("Expected codex or claude.")
    role = msg.get("role")
    if role not in ("user", "assistant"):
        return [], 0
    parts, skipped = blocks(role, msg.get("content"), include_tools)
    for part in parts:
        if msg_id:
            part.details["message_id"] = msg_id
        if msg.get("phase"):
            part.details["phase"] = msg["phase"]
        if part.kind == "attachment":
            part.details["role"] = role
    return parts, skipped


def capture_error(store: Store, client: str, session: str, reason: str) -> None:
    with store.transaction(write=True) as db:
        db.execute(
            "INSERT OR REPLACE INTO capture_errors VALUES (?,?,?)", (client, session, reason)
        )


def ingest(
    store: Store,
    path: Path,
    client: str,
    session: str,
    topic: str = "main",
    *,
    include_tools: bool = False,
    live: bool = False,
    project: Path | None = None,
) -> Json:
    """Commit a contiguous batch and its cursor together. Retries never advance past bad input."""
    identifier(session, "session")
    identifier(topic, "topic")
    if client not in {"codex", "claude"}:
        raise ValueError("Unknown transcript format.")
    try:
        return _ingest(store, path, client, session, topic, include_tools, live, project)
    except (ValueError, OSError, AttributeError, TypeError, RecursionError) as exc:
        # Only a short category is shared with the next client, never arbitrary error text or paths.
        capture_error(
            store, client, session, "Transcript import failed. Check the local file and replay."
        )
        if isinstance(exc, (AttributeError, TypeError, RecursionError)):
            raise ValueError("Unsupported transcript data. Cursor unchanged.") from exc
        raise


@contextmanager
def _stream(path: Path):
    if path.suffix != ".zst":
        with path.open("rb") as stream:
            yield stream
        return
    try:
        from compression import zstd
    except ImportError as exc:
        raise ValueError("Use Python 3.14+ to read .jsonl.zst archives.") from exc
    try:
        with zstd.open(path, "rb") as stream:
            yield stream
    except (zstd.ZstdError, EOFError) as exc:
        raise ValueError("Incomplete or invalid Zstandard archive.") from exc


def _parse_line(
    raw: bytes, lines: int, client: str, include_tools: bool, project: Path | None, session: str
) -> tuple[list[Part], int]:
    if not raw.strip():
        return [], 0
    try:
        record = json.loads(raw)
    except (ValueError, UnicodeError) as exc:
        raise ValueError(f"Invalid JSON at line {lines}. Cursor unchanged.") from exc
    if not isinstance(record, dict):
        raise ValueError(f"Expected a JSON object at line {lines}.")
    record_type = record.get("type")
    if (client == "codex" and record_type in {"user", "assistant"}) or (
        client == "claude" and record_type in {"session_meta", "response_item", "event_msg"}
    ):
        raise ValueError(f"Transcript format does not match --client {client} at line {lines}.")
    if project is not None:
        meta = (
            record.get("payload", {})
            if client == "codex" and record.get("type") == "session_meta"
            else {}
        )
        root = meta.get("cwd") if client == "codex" else record.get("cwd")
        sid = meta.get("id") if client == "codex" else record.get("sessionId")
        if (root and not Path(root).resolve().is_relative_to(project)) or (sid and sid != session):
            raise ValueError(f"Source scope mismatch on line {lines}.")
    parts, ignored = decode(client, record, include_tools)
    for part in parts:
        part.details.update(at=record.get("timestamp"), line=lines)
    return parts, ignored


def _ingest(
    store: Store,
    path: Path,
    client: str,
    session: str,
    topic: str,
    include_tools: bool,
    live: bool,
    project: Path | None,
) -> Json:
    if not path.is_file():
        raise ValueError("Transcript must be a regular JSONL file.")
    with _stream(path) as stream, store.transaction(write=True) as db:

        def fingerprint(offset: int) -> str:
            # A short continuity guard, not a proof that an entire transcript is immutable.
            start = max(0, offset - 4096)
            stream.seek(0)
            head = stream.read(min(offset, 4096))
            stream.seek(start)
            end = stream.read(offset - start)
            stream.seek(offset)
            return digest(head + end)

        cursor = db.execute(
            "SELECT * FROM imports WHERE source=? AND session=?", (client, session)
        ).fetchone()
        offset = lines = skipped = omissions = saved = 0
        if cursor:
            if cursor["topic"] != topic or cursor["include_tools"] != include_tools:
                raise ValueError(
                    "Session is already bound to another topic or tool policy. Use a new space or session."
                )
            offset, lines, skipped, omissions = (
                cursor[x] for x in ("byte_offset", "lines", "skipped_tools", "omissions")
            )
            if (path.suffix != ".zst" and path.stat().st_size < offset) or fingerprint(
                offset
            ) != cursor["fingerprint"]:
                raise ValueError(
                    "Source transcript was truncated or changed. Retain the old record and use a new session."
                )
        pending = False
        while raw := stream.readline():
            if live and not raw.endswith(b"\n"):
                pending = True
                break
            lines += 1
            offset = stream.tell()
            parts, ignored = _parse_line(raw, lines, client, include_tools, project, session)
            skipped += ignored
            for index, part in enumerate(parts):
                result = store.append(
                    db,
                    source=client,
                    session=session,
                    key=f"line:{lines}:{index}",
                    topic=topic,
                    kind=part.kind,
                    content=part.text,
                    details=part.details,
                    objects=part.objects,
                )
                saved += not result["duplicate"]
                omissions += part.kind == "gap"
        if not live and not cursor and lines and not saved and not skipped:
            raise ValueError(
                "No supported public records found. Check --client and transcript format."
            )
        db.execute(
            "INSERT OR REPLACE INTO imports VALUES(?,?,?,?,?,?,?,?,?)",
            (
                client,
                session,
                topic,
                offset,
                lines,
                fingerprint(offset),
                include_tools,
                skipped,
                omissions,
            ),
        )
        if pending:
            db.execute(
                "INSERT OR REPLACE INTO capture_errors VALUES (?,?,?)",
                (client, session, "Waiting for a complete JSONL line."),
            )
        else:
            db.execute("DELETE FROM capture_errors WHERE source=? AND session=?", (client, session))
        return {
            "new_events": saved,
            "lines": lines,
            "byte_offset": offset,
            "skipped_tool_records": skipped,
            "missing_parts": omissions,
            "partial_line": pending,
        }


def audit(store: Store, path: Path, client: str, session: str) -> Json:
    """Reconcile the original file against the stored public projection, without changing either."""
    if not path.is_file():
        raise ValueError("Select a regular transcript file.")
    with store.transaction() as db, _stream(path) as stream:
        cursor = db.execute(
            "SELECT * FROM imports WHERE source=? AND session=?", (client, session)
        ).fetchone()
        if not cursor:
            raise ValueError("This session has no import to compare against.")
        stored = db.execute(
            """SELECT event_key,topic,kind,content,details FROM events
            WHERE source=? AND session=? AND event_key GLOB 'line:*' ORDER BY id""",
            (client, session),
        )
        lines = events = files = missed = skipped = 0
        while raw := stream.readline():
            lines += 1
            try:
                parts, ignored = _parse_line(
                    raw, lines, client, bool(cursor["include_tools"]), None, session
                )
            except (TypeError, AttributeError, RecursionError) as exc:
                raise ValueError(f"Unsupported record at line {lines}.") from exc
            skipped += ignored
            for index, part in enumerate(parts):
                expected = (
                    f"line:{lines}:{index}",
                    cursor["topic"],
                    part.kind,
                    part.text,
                    encoded(part.details),
                )
                row = stored.fetchone()
                if not row or tuple(row) != expected:
                    raise ValueError(f"Source mismatch at line {lines}, part {index + 1}.")
                for sha, data in part.objects.items():
                    obj = db.execute("SELECT data FROM objects WHERE hash=?", (sha,)).fetchone()
                    if not obj or data != obj[0]:
                        raise ValueError(f"Attachment mismatch at line {lines}.")
                    files += 1
                events += 1
                missed += part.kind == "gap"
        if (
            stored.fetchone()
            or cursor["lines"] != lines
            or cursor["byte_offset"] != stream.tell()
            or skipped != cursor["skipped_tools"]
            or missed != cursor["omissions"]
        ):
            raise ValueError(
                "Source length, record count or capture policy differs from saved import."
            )
        return {
            "matched_events": events,
            "matched_attachments": files,
            "lines": lines,
            "missing_parts": missed,
            "skipped_tool_records": skipped,
        }
