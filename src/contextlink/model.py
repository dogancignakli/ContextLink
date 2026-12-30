"""One explicit network operation, 'model fetch'. Inference only opens verified local files."""

from __future__ import annotations

import hashlib
import os
import tempfile
from dataclasses import dataclass
from http.client import HTTPException
from pathlib import Path
from typing import Literal
from urllib.request import urlopen

WINDOW = 256
OVERLAP = 32


@dataclass(frozen=True)
class Model:
    repository: str
    revision: str
    dimensions: int
    pooling: Literal["mean", "cls"]
    files: dict[str, tuple[int, str]]
    query_prefix: str = ""
    passage_prefix: str = ""

    @property
    def key(self) -> str:
        # Changing pooling, tokenization or chunk boundaries requires a new cache generation.
        return f"{self.repository}:{self.revision}:int8:{self.pooling}-v1:{WINDOW}:{OVERLAP}"


DEFAULT_ENCODER = "bge-m3"
MODELS = {
    "bge-m3": Model(
        "Xenova/bge-m3",
        "4de13258303883538bd53b696b452bf8099f0858",
        1024,
        "cls",
        {
            "tokenizer.json": (
                17_082_821,
                "6710678b12670bc442b99edc952c4d996ae309a7020c1fa0096dd245c2faf790",
            ),
            "onnx/model_quantized.onnx": (
                569_694_530,
                "0826f8c1ab9edf1801db86c61919d4d108e8bfc0b809ec823ad366882ff0b77d",
            ),
        },
    ),
    "e5-small": Model(
        "Xenova/multilingual-e5-small",
        "761b726dd34fb83930e26aab4e9ac3899aa1fa78",
        384,
        "mean",
        {
            "tokenizer.json": (
                17_082_730,
                "0b44a9d7b51c3c62626640cda0e2c2f70fdacdc25bbbd68038369d14ebdf4c39",
            ),
            "onnx/model_quantized.onnx": (
                118_308_185,
                "f80102d3f2a1229f387d3c81909990d8945513e347b0eab049f7de3c6f98c193",
            ),
        },
        query_prefix="query: ",
        passage_prefix="passage: ",
    ),
}


class Unavailable(ValueError):
    """A recoverable local search failure, suitable for a lexical fallback."""


def selected(name: str | None = None) -> Model:
    choice = name or os.environ.get("CONTEXTLINK_ENCODER", DEFAULT_ENCODER)
    if choice not in MODELS:
        raise Unavailable(f"Unknown encoder. Choose one of {', '.join(MODELS)}.")
    return MODELS[choice]


def model_dir(directory: Path | None = None, model: Model | None = None) -> Path:
    spec = model or selected()
    folder = f"{spec.repository.split('/')[-1]}-{spec.revision[:12]}"
    default = Path.home() / ".cache" / "contextlink" / folder
    return (directory or Path(os.environ.get("CONTEXTLINK_MODEL_DIR", default))).expanduser()


def valid(path: Path, size: int, checksum: str) -> bool:
    if path.is_symlink() or not path.is_file() or path.stat().st_size != size:
        return False
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest() == checksum


def model_status(directory: Path, *, fetch: bool = False, model: Model | None = None) -> dict:
    spec = model or selected()
    if directory.is_symlink():
        raise Unavailable("Use a regular model directory.")
    if fetch:
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    files = {}
    for name, (size, checksum) in spec.files.items():
        target = directory / Path(name).name
        verified = valid(target, size, checksum)
        if not verified and fetch:
            if target.is_symlink() or target.exists():
                raise Unavailable(
                    f"Unverified {target.name}. Move it aside or choose an empty --model-dir."
                )
            url = f"https://huggingface.co/{spec.repository}/resolve/{spec.revision}/{name}"
            with tempfile.TemporaryDirectory(dir=directory) as temp:
                staging = Path(temp) / target.name
                try:
                    with urlopen(url, timeout=90) as response, staging.open("xb") as stream:
                        if not response.geturl().startswith("https://"):
                            raise Unavailable("Model download requires HTTPS.")
                        while data := response.read(1024 * 1024):
                            if stream.tell() + len(data) > size:
                                raise Unavailable("Model download exceeded the expected size.")
                            stream.write(data)
                except (OSError, HTTPException) as exc:
                    raise Unavailable(f"Download failed for {name}. Retry model fetch.") from exc
                if not valid(staging, size, checksum):
                    raise Unavailable(f"Checksum mismatch for {name}. Retry model fetch.")
                staging.chmod(0o600)
                try:
                    os.link(staging, target)
                except FileExistsError:
                    if not valid(target, size, checksum):
                        raise Unavailable("Model path changed during download.") from None
            verified = True
        files[name] = verified
    return {
        "model": spec.repository,
        "revision": spec.revision,
        "dimensions": spec.dimensions,
        "path": str(directory.absolute()),
        "verified": files,
        "ready": all(files.values()),
    }


def require_model(directory: Path, model: Model) -> None:
    if not model_status(directory, model=model)["ready"]:
        raise Unavailable("Model missing or invalid. Run 'contextlink model fetch'.")
