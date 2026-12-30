import hashlib
import io
import json
import subprocess
import sys
from dataclasses import replace
from pathlib import Path

import pytest

from contextlink import model
from contextlink.model import Unavailable, model_status


class Response(io.BytesIO):
    def geturl(self):
        return "https://example.invalid/model"


@pytest.fixture
def files(monkeypatch):
    body = b"data"
    monkeypatch.setenv("CONTEXTLINK_ENCODER", model.DEFAULT_ENCODER)
    spec = model.selected()
    files = {"onnx/test.onnx": (len(body), hashlib.sha256(body).hexdigest())}
    monkeypatch.setitem(model.MODELS, model.DEFAULT_ENCODER, replace(spec, files=files))
    return body


def test_model_fetch_is_explicit_pinned_verified_and_reusable(tmp_path, monkeypatch, files):
    calls = []

    def download(url, timeout):
        calls.append(url)
        return Response(files)

    monkeypatch.setattr(model, "urlopen", download)
    root = tmp_path / "new"
    assert not model_status(root)["ready"] and not root.exists()
    assert calls == []
    assert model_status(root, fetch=True)["ready"]
    assert model_status(root, fetch=True)["ready"]
    assert calls == [
        f"https://huggingface.co/{model.selected().repository}/resolve/{model.selected().revision}/onnx/test.onnx"
    ]
    file = root / "test.onnx"
    assert file.read_bytes() == files
    file.write_bytes(b"oops")
    assert not model_status(root)["ready"]
    with pytest.raises(Unavailable, match="Move it aside"):
        model_status(root, fetch=True)
    assert file.read_bytes() == b"oops"


@pytest.mark.parametrize("payload", [b"fake", b"oversized", b""])
def test_model_download_rejects_untrusted_or_partial_bytes(tmp_path, monkeypatch, files, payload):
    monkeypatch.setattr(model, "urlopen", lambda *args, **kwargs: Response(payload))
    with pytest.raises(Unavailable):
        model_status(tmp_path, fetch=True)
    assert not list(tmp_path.iterdir())


def test_refuse_model_symlink(tmp_path, files):
    original = tmp_path / "original"
    original.write_bytes(files)
    (tmp_path / "test.onnx").symlink_to(original)
    with pytest.raises(Unavailable):
        model_status(tmp_path, fetch=True)
    assert original.read_bytes() == files


def test_cli_model_and_config_never_create_app_data(tmp_path):
    name = tmp_path / "model"
    home = tmp_path / "private"

    def run(*args):
        output = subprocess.check_output(
            [
                sys.executable,
                "-I",
                "-m",
                "contextlink",
                "--home",
                str(home),
                "--model-dir",
                str(name),
                *args,
            ],
            cwd=tmp_path,
            timeout=10,
        )
        return json.loads(output)

    assert not run("model", "status")["ready"]
    config = run(
        "--space", "demo", "config", "--client", "claude", "--project", str(tmp_path), "--capture"
    )
    args = config[".mcp.json"]["mcpServers"]["contextlink"]["args"]
    assert Path(args[args.index("--model-dir") + 1]) == name
    assert "--model-dir" not in str(config[".claude/settings.local.json"])
    assert not name.exists() and not home.exists()
