"""Local administrative commands. Only 'serve' accepts MCP messages."""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
from importlib.metadata import version
from pathlib import Path

from .backup import backup, redact, restore
from .hooks import hook, templates
from .model import DEFAULT_ENCODER, MODELS, model_dir, model_status, selected
from .store import Store, database
from .transcripts import attach_file, audit, capture_errors, ingest


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(prog="contextlink", description=__doc__)
    root.add_argument(
        "--version", action="version", version=f"contextlink {version('contextlink')}"
    )
    root.add_argument(
        "--home",
        type=Path,
        default=os.environ.get("CONTEXTLINK_HOME", "~/.contextlink"),
        help="Private local directory (default ~/.contextlink)",
    )
    root.add_argument("--space", help="Workspace name, required except for model and spaces")
    root.add_argument(
        "--encoder",
        choices=tuple(MODELS),
        default=os.getenv("CONTEXTLINK_ENCODER", DEFAULT_ENCODER),
        help="Local embedding model shared by all clients of a space",
    )
    root.add_argument(
        "--model-dir",
        type=Path,
        default=os.environ.get("CONTEXTLINK_MODEL_DIR"),
        help="Override CONTEXTLINK_MODEL_DIR",
    )
    cmd = root.add_subparsers(dest="action", required=True)
    cmd.add_parser("spaces", help="List local workspaces")
    cmd.add_parser("topics", help="List topics in a workspace")
    history = cmd.add_parser("history", help="Page through original event previews")
    for field in ("source", "session", "topic", "kind"):
        history.add_argument("--" + field)
    history.add_argument("--after", type=int, default=0)
    history.add_argument("--limit", type=int, default=20)
    read = cmd.add_parser("read-event", aliases=["read_event"], help="Read a source record by ID")
    read.add_argument("id", type=int)
    read.add_argument("--offset", type=int, default=0)
    read.add_argument("--limit", type=int, default=8000)
    blob = cmd.add_parser("read-attachment", help="Read a verified base64 byte range")
    blob.add_argument("sha256")
    blob.add_argument("--offset", type=int, default=0)
    blob.add_argument("--limit", type=int, default=12000)
    clean = cmd.add_parser(
        "redact", help="Write a separate sanitized copy and preserve the original"
    )
    clean.add_argument("--to", required=True, help="New workspace name")
    clean.add_argument("--event", type=int, action="append", required=True)
    alerts = cmd.add_parser("capture-errors", help="List or acknowledge a capture error")
    alerts.add_argument("--acknowledge", action="store_true")
    alerts.add_argument("--client", choices=("codex", "claude"))
    alerts.add_argument("--session")
    alias = cmd.add_parser("alias", help="Manage workspace-specific search expansions")
    actions = alias.add_subparsers(dest="operation", required=True)
    actions.add_parser("list")
    pair = actions.add_parser("set")
    pair.add_argument("term")
    pair.add_argument("expansion")
    actions.add_parser("remove").add_argument("term")
    model = cmd.add_parser("model", help="Manage the shared, local embedding model")
    model.add_argument("operation", choices=("status", "fetch"))
    index = cmd.add_parser("index", help="Build or resume the local semantic index")
    choice = index.add_mutually_exclusive_group()
    choice.add_argument("--status", action="store_true", help="Show progress without indexing")
    choice.add_argument("--rebuild", action="store_true", help="Regenerate derived vectors only")
    search = cmd.add_parser("search", help="Search one space using local evidence")
    search.add_argument("query")
    search.add_argument("--mode", choices=("hybrid", "lexical", "semantic"), default="hybrid")
    search.add_argument("--topic")
    search.add_argument("--limit", type=int, default=10)
    search.add_argument("--offset", type=int, default=0)
    search.add_argument("--explain", action="store_true")
    serve = cmd.add_parser("serve", help="Start an MCP stdio server")
    serve.add_argument("--client", required=True, help="Trusted source label for writes")
    access = serve.add_mutually_exclusive_group()
    access.add_argument("--read-only", action="store_true")
    resume = cmd.add_parser("resume", help="Read the latest handoff and recent changes")
    resume.add_argument("--topic", default="main")
    resume.add_argument("--reference", type=int, action="append")
    verify = cmd.add_parser("verify", help="Check DB integrity, content hashes and search index")
    verify.add_argument(
        "--strict", action="store_true", help="Also fail on known omissions or capture errors"
    )
    for name in ("backup", "restore"):
        action = cmd.add_parser(
            name,
            help="Create a verified snapshot" if name == "backup" else "Restore to a NEW space",
        )
        action.add_argument("file", type=Path)
    add = cmd.add_parser("attach", help="Archive a specific local file")
    add.add_argument("file", type=Path)
    add.add_argument("--key", required=True)
    add.add_argument("--topic", default="main")
    config = cmd.add_parser("config", help="Print settings fragments without installing them")
    for action in (serve, config):
        action.add_argument(
            "--model-idle-seconds",
            type=int,
            default=0,
            help="Release the encoder and matrix after this much inactivity (0 keeps them loaded)",
        )
    config.add_argument("--out", type=Path, help="Write fragments to a NEW staging directory")
    recording = config.add_mutually_exclusive_group()
    recording.add_argument(
        "--capture",
        action="store_true",
        help="Include automatic public transcript capture commands",
    )
    for group in (access, recording):
        group.add_argument(
            "--manual-save",
            action="store_true",
            help="Instruct the assistant to save notes and handoffs only on explicit request",
        )
    receive = cmd.add_parser("hook", help="Process a local client hook on stdin")
    load = cmd.add_parser("import", help="Ingest an explicitly selected JSONL session")
    load.add_argument("file", type=Path)
    load.add_argument("--session", required=True)
    load.add_argument("--topic", default="main")
    compare = cmd.add_parser(
        "audit", help="Compare all supported source messages and attachments to a saved import"
    )
    compare.add_argument("file", type=Path)
    compare.add_argument("--session", required=True)
    compare.add_argument("--client", choices=("codex", "claude"), required=True)
    for action in (config, receive, load):
        action.add_argument("--client", choices=("codex", "claude"), required=True)
        action.add_argument(
            "--include-tools",
            action="store_true",
            help="Archive tool I/O which may contain sensitive data",
        )
    for action in (config, receive):
        action.add_argument("--topic", default="main", help="Destination for captured records")
        action.add_argument(
            "--project", type=Path, required=True, help="Project root allowed to trigger capture"
        )
    return root


def run(args: argparse.Namespace) -> dict | None:
    if args.action == "spaces":
        from .store import spaces

        return {"spaces": spaces(args.home)}
    if args.action == "model":
        spec = selected(args.encoder)
        return model_status(
            model_dir(args.model_dir, spec), fetch=args.operation == "fetch", model=spec
        )
    if not args.space:
        raise ValueError("Specify --space for this command.")
    home = args.home
    space = args.space
    match args.action:
        case "config":
            fragments = templates(
                home,
                space,
                args.client,
                args.project,
                args.capture,
                args.include_tools,
                args.model_dir,
                args.encoder,
                manual_save=args.manual_save,
                idle_seconds=args.model_idle_seconds,
                topic=args.topic,
            )
            if args.out is None:
                return fragments
            output = args.out.expanduser()
            output.mkdir(parents=True, exist_ok=False)
            for name, content in fragments.items():
                dest = output / name
                dest.parent.mkdir(parents=True, exist_ok=True)
                with dest.open("x", encoding="utf-8") as stream:
                    stream.write(
                        content
                        if isinstance(content, str)
                        else json.dumps(content, indent=2) + "\n"
                    )
            return {"directory": str(output.absolute()), "files": list(fragments)}
        case "restore":
            return restore(home, space, args.file)
        case "backup":
            return backup(home, space, args.file)
    if args.action not in {"serve", "import", "attach", "hook"} or getattr(
        args, "read_only", False
    ):
        path = database(home, space)
        if not path.is_file() or not path.stat().st_size:
            raise ValueError("No existing database for that space.")
    store = Store(home, space, read_only=getattr(args, "read_only", False))
    match args.action:
        case "topics":
            return store.topics()
        case "history":
            return store.history(
                source=args.source,
                session=args.session,
                topic=args.topic,
                kind=args.kind,
                limit=args.limit,
                after=args.after,
            )
        case "read-event" | "read_event":
            return store.read(args.id, args.offset, args.limit)
        case "read-attachment":
            return store.attachment(args.sha256, args.offset, args.limit)
        case "redact":
            return redact(store, args.to, args.event)
        case "capture-errors":
            if args.acknowledge and not (args.client and args.session):
                raise ValueError("Provide --client and --session to acknowledge an alert.")
            if not args.acknowledge and (args.client or args.session):
                raise ValueError("Use --acknowledge to close a specific alert.")
            return capture_errors(store, args.client, args.session)
        case "alias":
            from .ranking import aliases

            return aliases(
                store, args.operation, getattr(args, "term", None), getattr(args, "expansion", None)
            )
        case "serve":
            from .search import SearchEngine
            from .server import build_server

            engine = SearchEngine(
                store,
                directory=args.model_dir,
                model=selected(args.encoder),
                read_only=args.read_only,
                background=True,
                idle_seconds=args.model_idle_seconds,
            )
            try:
                build_server(
                    store,
                    args.client,
                    read_only=args.read_only,
                    manual_save=args.manual_save,
                    engine=engine,
                ).run(transport="stdio")
            finally:
                engine.close()
            return None
        case "index" | "search":
            from .search import SearchEngine

            engine = SearchEngine(store, directory=args.model_dir, model=selected(args.encoder))
            if args.action == "index":
                return engine.index(rebuild=args.rebuild, status=args.status)
            return engine.search(
                args.query,
                mode=args.mode,
                topic=args.topic,
                limit=args.limit,
                offset=args.offset,
                explain=args.explain,
            )
        case "resume":
            return store.resume(args.topic, references=args.reference)
        case "audit":
            return audit(store, args.file, args.client, args.session)
        case "hook":
            event = json.load(sys.stdin)
            if not isinstance(event, dict):
                raise ValueError("Expected a hook object.")
            return hook(
                store, args.client, args.project, event, args.include_tools, topic=args.topic
            )
        case "import":
            return ingest(
                store,
                args.file,
                args.client,
                args.session,
                args.topic,
                include_tools=args.include_tools,
            )
        case "attach":
            return attach_file(store, args.file, args.key, args.topic)
        case "verify":
            from .vectors import verify_cache

            result = store.verify()
            with store.transaction() as db:
                result["vector_cache"] = verify_cache(db)
                stats = db.execute(
                    "SELECT coalesce(sum(skipped_tools),0),coalesce(sum(omissions),0) FROM imports"
                ).fetchone()
                result.update(
                    skipped_tool_records=stats[0],
                    missing_parts=stats[1],
                    capture_errors=db.execute("SELECT count(*) FROM capture_errors").fetchone()[0],
                    acknowledged_errors=db.execute("SELECT count(*) FROM closed_errors").fetchone()[
                        0
                    ],
                    redacted_events=db.execute(
                        "SELECT count(*) FROM events WHERE kind='redacted'"
                    ).fetchone()[0],
                )
            if args.strict and (
                any(stats) or result["capture_errors"] or result["redacted_events"]
            ):
                raise ValueError(
                    "Known exclusions, gaps or capture errors. Run verify without --strict for counts."
                )
            return result
        case _:
            raise ValueError("Unknown command.")


def main() -> int:
    os.umask(0o077)
    args = parser().parse_args()
    try:
        result = run(args)
        if result is not None:
            print(
                json.dumps(result, ensure_ascii=False, indent=None if args.action == "hook" else 2)
            )
    except (OSError, ValueError, sqlite3.Error) as exc:
        print(f"ContextLink: {exc}", file=sys.stderr)
        return 1
    return 0
