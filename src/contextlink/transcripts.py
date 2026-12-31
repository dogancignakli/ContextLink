"""Allowlisted public message formats. Raw sessions are never copied wholesale."""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import mimetypes
import re
from contextlib import contextmanager
from dataclasses import dataclass, field
from importlib import import_module
from pathlib import Path

from .store import MAX_BLOB, Json, Store, digest, encoded, identifier, now

MAX_MESSAGE_CHARS = 100_000
MAX_LINE_BYTES = 48 * 1024 * 1024


class UnsafeTranscript(ValueError):
    """A file-level mismatch must stop capture without advancing the cursor."""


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


def capture_errors(store: Store, client: str | None = None, session: str | None = None) -> Json:
    """Explicitly close one alert, keeping a separate audit trail."""
    if (client is None) != (session is None):
        raise ValueError("Specify both client and session to acknowledge an alert.")
    with store.transaction(write=client is not None) as db:
        if client is not None:
            row = db.execute(
                "DELETE FROM capture_errors WHERE source=? AND session=? RETURNING reason",
                (client, session),
            ).fetchone()
            if not row:
                raise ValueError("No open capture error for that client and session.")
            db.execute(
                "INSERT INTO closed_errors VALUES (?,?,?,?)", (client, session, row[0], now())
            )
        return {
            "open": [
                dict(r) for r in db.execute("SELECT * FROM capture_errors ORDER BY source,session")
            ],
            "acknowledged": [
                dict(r) for r in db.execute("SELECT * FROM closed_errors ORDER BY rowid DESC")
            ],
        }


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
    """Commit records, explicit live gaps and their cursor together. File imports stay strict."""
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
        zstd = import_module("compression.zstd")
    except ImportError as exc:
        raise ValueError("Use Python 3.14+ to read .jsonl.zst archives.") from exc
    try:
        with zstd.open(path, "rb") as stream:
            yield stream
    except (zstd.ZstdError, EOFError) as exc:
        raise ValueError("Incomplete or invalid Zstandard archive.") from exc


def _parse_line(
    raw: bytes,
    lines: int,
    client: str,
    include_tools: bool,
    project: Path | None,
    session: str,
    *,
    split: bool = True,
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
        raise UnsafeTranscript(
            f"Transcript format does not match --client {client} at line {lines}."
        )
    if project is not None:
        meta = (
            record.get("payload", {})
            if client == "codex" and record.get("type") == "session_meta"
            else {}
        )
        if not isinstance(meta, dict):
            raise UnsafeTranscript(f"Invalid session metadata at line {lines}.")
        root = meta.get("cwd") if client == "codex" else record.get("cwd")
        sid = meta.get("id") if client == "codex" else record.get("sessionId")
        if sid and sid != session:
            raise UnsafeTranscript(f"Source scope mismatch on line {lines}.")
        if root and (
            not isinstance(root, str)
            or not Path(root).is_absolute()
            or not Path(root).resolve().is_relative_to(project)
        ):
            if client == "codex":
                raise UnsafeTranscript(f"Source scope mismatch on line {lines}.")
            raise ValueError(f"Record outside project on line {lines}.")
    parts, ignored = decode(client, record, include_tools)
    for part in parts:
        part.details.update(at=record.get("timestamp"), line=lines)
    if not split:
        return parts, ignored
    result = []
    for part in parts:
        if part.objects or len(part.text) <= MAX_MESSAGE_CHARS:
            result.append(part)
            continue
        for start in range(0, len(part.text), MAX_MESSAGE_CHARS):
            details = part.details | {"text_offset": start, "original_length": len(part.text)}
            result.append(Part(part.kind, part.text[start : start + MAX_MESSAGE_CHARS], details))
    return result, ignored


def _lines(stream):
    """Consume one record at a time, retaining only a digest for oversized lines."""
    while raw := stream.readline(MAX_LINE_BYTES + 1):
        if len(raw) <= MAX_LINE_BYTES:
            yield raw, None, raw.endswith(b"\n")
            continue
        checksum = hashlib.sha256(raw)
        while raw and not raw.endswith(b"\n"):
            raw = stream.readline(64 * 1024)
            checksum.update(raw)
        yield b"", checksum.hexdigest(), raw.endswith(b"\n")


def _gap(sha: str, line: int) -> Part:
    part = missing("Live record omitted. Review this line locally.")
    part.details.update(line=line, omitted_line_sha256=sha)
    return part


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
        for raw, oversized, complete in _lines(stream):
            if live and not complete:
                pending = True
                break
            lines += 1
            offset = stream.tell()
            try:
                if oversized:
                    raise ValueError(f"Transcript line {lines} exceeds 48 MiB. Split the source.")
                parts, ignored = _parse_line(raw, lines, client, include_tools, project, session)
                for part in parts:
                    # Catch malformed Unicode and non-finite metadata before any part is written.
                    part.text.encode()
                    encoded(part.details).encode()
            except UnsafeTranscript:
                raise
            except (ValueError, TypeError, AttributeError, RecursionError):
                if not live:
                    raise
                parts, ignored = [_gap(oversized or digest(raw), lines)], 0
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
        omitted = {
            json.loads(r[0])["line"]: json.loads(r[0])["omitted_line_sha256"]
            for r in db.execute(
                """SELECT details FROM events WHERE source=? AND session=? AND kind='gap'
            AND json_extract(details,'$.omitted_line_sha256') IS NOT NULL""",
                (client, session),
            )
        }
        legacy = {
            json.loads(r[0])["line"]
            for r in db.execute(
                """SELECT details FROM events
            WHERE source=? AND session=? AND event_key GLOB 'line:*' AND length(content)>?""",
                (client, session, MAX_MESSAGE_CHARS),
            )
        }
        for raw, oversized, _ in _lines(stream):
            lines += 1
            try:
                if lines in omitted:
                    if omitted[lines] != (oversized or digest(raw)):
                        raise ValueError(f"Source mismatch at line {lines}.")
                    parts, ignored = [_gap(omitted[lines], lines)], 0
                elif oversized:
                    raise ValueError(f"Transcript line {lines} exceeds 48 MiB.")
                else:
                    parts, ignored = _parse_line(
                        raw,
                        lines,
                        client,
                        bool(cursor["include_tools"]),
                        None,
                        session,
                        split=lines not in legacy,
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
