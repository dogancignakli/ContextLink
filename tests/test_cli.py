"""Run the packaged commands without touching either host or the real home directory."""

import json
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest


def cli(root: Path, *arguments, space="lab", ok=True):
    result = subprocess.run(
        [
            sys.executable,
            "-I",
            "-m",
            "contextlink",
            "--space",
            space,
            "--home",
            str(root / "local"),
            *arguments,
        ],
        cwd=root,
        timeout=20,
        text=True,
        capture_output=True,
    )
    assert (result.returncode == 0) == ok, result.stderr
    return json.loads(result.stdout) if ok else result.stderr


def test_config_is_explicit_and_refuses_existing_files(tmp_path):
    project = tmp_path / "site"
    project.mkdir()
    plain = cli(tmp_path, "config", "--client", "claude", "--project", project)
    assert list(plain) == [".mcp.json"]
    assert not list(project.iterdir())
    out = tmp_path / "stage"
    args = ("config", "--client", "codex", "--project", project, "--capture", "--out", out)
    out_paths = cli(tmp_path, *args)["files"]
    assert ".codex/hooks.json" in out_paths
    server = tomllib.loads((out / ".codex/config.toml").read_text())["mcp_servers"]["contextlink"]
    assert server["args"][-1] == "codex"
    cli(tmp_path, *args, ok=False)
    assert not (tmp_path / "local").exists()
    assert not list(project.iterdir())


@pytest.mark.parametrize("client", ["codex", "claude"])
def test_manual_save_config_has_no_capture_hooks(tmp_path, client):
    args = ("config", "--client", client, "--project", tmp_path, "--manual-save")
    settings = cli(tmp_path, *args)
    if client == "codex":
        assert list(settings) == [".codex/config.toml"]
        server = tomllib.loads(settings[".codex/config.toml"])["mcp_servers"]["contextlink"]
    else:
        assert list(settings) == [".mcp.json"]
        server = settings[".mcp.json"]["mcpServers"]["contextlink"]
    assert server["args"][-4:] == ["serve", "--client", client, "--manual-save"]
    assert "--capture" in cli(tmp_path, *args, "--capture", ok=False)
    assert "--capture" in cli(tmp_path, *args, "--include-tools", ok=False)
    assert "--read-only" in cli(
        tmp_path, "serve", "--client", client, "--manual-save", "--read-only", ok=False
    )
    assert not (tmp_path / "local").exists()


def test_nonexistent_and_unknown_transcript_do_not_claim_success(tmp_path):
    assert "No existing" in cli(tmp_path, "verify", ok=False)
    assert not (tmp_path / "local").exists()
    file = tmp_path / "unknown.jsonl"
    file.write_text('{"type":"future_format"}\n')
    args = ("import", "--client", "codex", "--session", "session1", file)
    assert "No supported" in cli(tmp_path, *args, ok=False)
    file.write_text('{"type":"user","message":{"role":"user","content":"wrong client"}}\n')
    assert "does not match" in cli(tmp_path, *args, ok=False)
    assert "Known exclusions" in cli(tmp_path, "verify", "--strict", ok=False)


def test_archive_reimport_backup_and_restore(tmp_path):
    zstd = pytest.importorskip("compression.zstd")
    data = tmp_path / "session.jsonl.zst"
    lines = [
        {
            "type": "response_item",
            "payload": {
                "type": "message",
                "role": "user",
                "content": [{"type": "input_text", "text": "Deney"}],
            },
        },
        {
            "type": "response_item",
            "payload": {
                "type": "function_call_output",
                "output": [{"type": "input_image", "image_url": "data:image/png;base64,YWJj"}],
            },
        },
    ]
    raw = ("\n".join(map(json.dumps, lines)) + "\n").encode()
    data.write_bytes(zstd.compress(raw))
    args = ("import", "--client", "codex", "--session", "study-1", data, "--include-tools")
    assert cli(tmp_path, *args)["new_events"] == 2
    assert cli(tmp_path, *args)["new_events"] == 0
    audit = cli(tmp_path, "audit", "--client", "codex", "--session", "study-1", data)
    assert audit["matched_events"] == 2 and audit["matched_attachments"] == 1
    status = cli(tmp_path, "verify", "--strict")
    assert (status["verified_files"], status["verified_events"]) == (1, 2)
    backup = tmp_path / "backup.db"
    cli(tmp_path, "backup", backup)
    cli(tmp_path, "restore", backup, space="restored")
    state = cli(tmp_path, "resume", space="restored")
    assert state["last_user_message"]["text"] == "Deney"
    assert state["recent"][-1]["files"] == 1


def test_attach_gap_is_known_even_when_byte_integrity_passes(tmp_path):
    data = tmp_path / "session.jsonl"
    data.write_text(
        json.dumps(
            {
                "type": "user",
                "message": {
                    "role": "user",
                    "content": [
                        {
                            "type": "image",
                            "source": {"type": "url", "url": "https://example.invalid/test.png"},
                        }
                    ],
                },
            }
        )
    )
    cli(tmp_path, "import", "--client", "claude", "--session", "demo", data)
    assert cli(tmp_path, "verify")["missing_parts"] == 1
    cli(tmp_path, "verify", "--strict", ok=False)
    file = tmp_path / "example.csv"
    file.write_text("x,y\n1,2")
    data = cli(tmp_path, "attach", file, "--key", "file-1")
    assert data["files"][0]["name"] == file.name
    assert cli(tmp_path, "verify")["verified_files"] == 1


def test_audit_detects_same_length_edit_in_unexamined_middle(tmp_path):
    path = tmp_path / "mid.jsonl"
    items = [
        {"type": "user", "message": {"role": "user", "content": s}}
        for s in ("a" * 5000, "first", "x" * 5000)
    ]
    path.write_text("\n".join(map(json.dumps, items)) + "\n")
    options = ["--client", "claude", "--session", "preview", path]
    cli(tmp_path, "import", *options)
    assert cli(tmp_path, "audit", *options)["matched_events"] == 3
    path.write_text(path.read_text().replace("first", "other"))
    assert cli(tmp_path, "import", *options)["new_events"] == 0
    assert "line 2" in cli(tmp_path, "audit", *options, ok=False)
    assert cli(tmp_path, "verify", "--strict")["verified_events"] == 3
