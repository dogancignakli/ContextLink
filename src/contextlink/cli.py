"""Local administrative commands. Only 'serve' accepts MCP messages."""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
from pathlib import Path

from .backup import backup, restore
from .hooks import hook, templates
from .model import DEFAULT_ENCODER, MODELS, model_dir, model_status, selected
from .store import Store, database
from .transcripts import attach_file, audit, ingest


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(prog="contextlink", description=__doc__)
    root.add_argument(
        "--home",
        type=Path,
        default=os.environ.get("CONTEXTLINK_HOME", "~/.contextlink"),
        help="Private local directory (default ~/.contextlink)",
    )
    root.add_argument("--space", help="Isolated workspace name, required except for model")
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
        action.add_argument(
            "--project", type=Path, required=True, help="Project root allowed to trigger capture"
        )
    return root


def run(args: argparse.Namespace) -> dict | None:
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
    if args.action in {"verify", "resume", "audit", "index", "search"} or getattr(
        args, "read_only", False
    ):
        path = database(home, space)
        if not path.is_file() or not path.stat().st_size:
            raise ValueError("No existing database for that space.")
    store = Store(home, space)
    match args.action:
        case "serve":
            from .search import SearchEngine
            from .server import build_server

            engine = SearchEngine(
                store,
                directory=args.model_dir,
                model=selected(args.encoder),
                read_only=args.read_only,
                background=True,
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
            return store.resume(args.topic)
        case "audit":
            return audit(store, args.file, args.client, args.session)
        case "hook":
            event = json.load(sys.stdin)
            if not isinstance(event, dict):
                raise ValueError("Expected a hook object.")
            return hook(store, args.client, args.project, event, args.include_tools)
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
                )
            if args.strict and (any(stats) or result["capture_errors"]):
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
