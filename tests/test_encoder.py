"""Exercise padding, pooling and model errors without network access or weights."""

from dataclasses import replace
from types import SimpleNamespace

import numpy as np
import pytest
from tokenizers import Tokenizer
from tokenizers.models import WordLevel
from tokenizers.pre_tokenizers import Whitespace

from contextlink.encoder import OnnxEncoder
from contextlink.model import MODELS, Unavailable


class Session:
    def get_inputs(self):
        return [SimpleNamespace(name="token_type_ids")]

    def run(self, outputs, feed):
        self.feed = feed
        ids = feed["input_ids"]
        return [np.stack((ids, np.ones_like(ids)), axis=-1).astype(np.float32)]


@pytest.fixture
def encoder(tmp_path, monkeypatch):
    tokenizer = Tokenizer(WordLevel({"[UNK]": 3, "ok": 4, "other": 5}, unk_token="[UNK]"))
    tokenizer.pre_tokenizer = Whitespace()
    tokenizer.save(str(tmp_path / "tokenizer.json"))
    monkeypatch.setattr("contextlink.encoder.ort.InferenceSession", lambda *a, **k: Session())
    return OnnxEncoder(tmp_path, replace(MODELS["bge-m3"], dimensions=2))


def test_offline_pooling_excludes_padding_and_preserves_order(encoder):
    data = encoder._run([[4, 5], [3]])
    np.testing.assert_allclose(
        data, [[4 / np.sqrt(17), 1 / np.sqrt(17)], [3 / np.sqrt(10), 1 / np.sqrt(10)]], rtol=1e-6
    )
    assert encoder.session.feed["attention_mask"].tolist() == [[1, 1], [1, 0]]
    assert encoder.session.feed["token_type_ids"].tolist() == [[0, 0], [0, 0]]
    encoder.model = replace(encoder.model, pooling="mean")
    pieces = [next(encoder.passages(text)) for text in ["ok other", "ok"]]
    data = encoder.embed(pieces)
    raw = np.array([[11, 4], [6, 3]], dtype=np.float32)
    np.testing.assert_allclose(data, raw / np.linalg.norm(raw, axis=1, keepdims=True), rtol=1e-6)
    assert encoder.query("ok").shape == (2,)


def test_long_input_errors_and_invalid_model_results(encoder, monkeypatch):
    text = "ok " * 3000
    spans = list(encoder.passages(text))
    assert spans[0].start == 0 and spans[-1].end == len(text)
    assert all(a.start < b.start < a.end for a, b in zip(spans, spans[1:], strict=False))
    with pytest.raises(Unavailable, match="512 tokens"):
        encoder.query(text)
    for invalid in (None, np.zeros((1, 1)), np.zeros((1, 1, 2)), np.full((1, 1, 2), np.nan)):
        monkeypatch.setattr(encoder.session, "run", lambda *_, bad=invalid: [bad])
        with pytest.raises(Unavailable, match="output"):
            encoder.query("ok")

    def fail(*_):
        raise RuntimeError("backend failed")

    monkeypatch.setattr(encoder.session, "run", fail)
    with pytest.raises(Unavailable, match="inference failed"):
        encoder.query("ok")
