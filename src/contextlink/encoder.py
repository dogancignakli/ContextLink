"""Offline dense retrieval. One passage or query becomes one unit-length float32 vector."""

from __future__ import annotations

import os
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import onnxruntime as ort
from tokenizers import Tokenizer

from .model import OVERLAP, WINDOW, Model, Unavailable

BATCH = 16


@dataclass(frozen=True)
class Passage:
    start: int
    end: int
    tokens: list[int]


class OnnxEncoder:
    """Instantiate after checking both files. No model hub or remote provider at runtime."""

    def __init__(self, directory: Path, model: Model):
        self.model = model
        self.dimensions = model.dimensions
        self.key = model.key
        self.tokenizer = Tokenizer.from_file(str(directory / "tokenizer.json"))
        self.tokenizer.no_truncation()
        self.tokenizer.no_padding()
        self.prefix = self.tokenizer.encode(
            model.passage_prefix.rstrip(), add_special_tokens=False
        ).ids
        options = ort.SessionOptions()
        options.intra_op_num_threads = min(4, os.cpu_count() or 1)
        options.inter_op_num_threads = 1
        # Short waits between operators, bounded so idle MCP processes yield the CPU.
        options.add_session_config_entry("session.intra_op.spin_duration_us", "100")
        options.add_session_config_entry("session.intra_op.spin_backoff_max", "8")
        self.session = ort.InferenceSession(
            str(directory / "model_quantized.onnx"),
            sess_options=options,
            providers=["CPUExecutionProvider"],
        )
        self.type_ids = any(node.name == "token_type_ids" for node in self.session.get_inputs())

    def passages(self, text: str) -> Iterator[Passage]:
        # Keep exact character offsets, even with Unicode and text longer than one model input.
        # Bound tokenizer memory on tool outputs. Re-tokenize only the overlap at a buffer edge.
        base = 0
        while base < len(text):
            part = text[base : base + 8192]
            encoded = self.tokenizer.encode(part, add_special_tokens=False)
            ids, offsets = encoded.ids, encoded.offsets
            if not ids:
                base += len(part)
                continue
            pos = 0
            while pos < len(ids):
                stop = min(pos + WINDOW, len(ids))
                left = 0 if pos == 0 else offsets[pos][0]
                right = len(part) if stop == len(ids) else offsets[stop - 1][1]
                # The pinned XLM-R tokenizer uses <s>=0, <pad>=1 and </s>=2.
                yield Passage(base + left, base + right, [0, *self.prefix, *ids[pos:stop], 2])
                if stop == len(ids):
                    break
                pos = stop - OVERLAP
            if base + len(part) == len(text):
                break
            advance = offsets[-OVERLAP][0] if len(ids) > OVERLAP else 0
            base += advance or len(part)

    def embed(self, passages: list[Passage]) -> np.ndarray:
        # Group similar lengths to avoid padding every short note to the longest message.
        order = sorted(range(len(passages)), key=lambda i: len(passages[i].tokens))
        result = np.empty((len(passages), self.dimensions), dtype=np.float32)
        for start in range(0, len(order), BATCH):
            indices = order[start : start + BATCH]
            result[indices] = self._run([passages[i].tokens for i in indices])
        return result

    def query(self, text: str) -> np.ndarray:
        ids = self.tokenizer.encode(self.model.query_prefix + text).ids
        if len(ids) > 512:
            raise Unavailable("Query exceeds 512 tokens. Shorten the search.")
        return self._run([ids])[0]

    def _run(self, rows: list[list[int]]) -> np.ndarray:
        width = max(map(len, rows))
        inputs = np.full((len(rows), width), 1, dtype=np.int64)
        mask = np.zeros_like(inputs)
        for i, row in enumerate(rows):
            inputs[i, : len(row)] = row
            mask[i, : len(row)] = 1
        feed = {"input_ids": inputs, "attention_mask": mask}
        if self.type_ids:
            feed["token_type_ids"] = np.zeros_like(inputs)
        try:
            hidden = self.session.run(None, feed)[0]
        except Exception as exc:
            raise Unavailable("Local ONNX inference failed. Check the model and runtime.") from exc
        if not isinstance(hidden, np.ndarray) or hidden.ndim != 3:
            raise Unavailable("Unexpected local model output.")
        if self.model.pooling == "cls":
            # BGE-M3 represents the whole passage with its first (CLS) token.
            pooled = hidden[:, 0, :]
        else:
            # E5 averages the token vectors excluding padding.
            pooled = np.einsum("btd,bt->bd", hidden, mask.astype(np.float32))
            pooled /= mask.sum(axis=1, keepdims=True)
        norms = np.linalg.norm(pooled, axis=1, keepdims=True)
        if not np.isfinite(norms).all() or (norms == 0).any():
            raise Unavailable("Invalid model output.")
        return pooled / norms
