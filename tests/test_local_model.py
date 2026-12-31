"""Opt in with CONTEXTLINK_TEST_MODEL=1. These tests never download data."""

import os
from pathlib import Path

import numpy as np
import pytest

from contextlink.model import model_dir
from contextlink.search import SearchEngine, load_encoder
from contextlink.store import Store

pytestmark = pytest.mark.skipif(
    os.environ.get("CONTEXTLINK_TEST_MODEL") != "1",
    reason="set CONTEXTLINK_TEST_MODEL=1 with the verified local model",
)


@pytest.fixture(scope="module")
def encoder():
    return load_encoder(model_dir())


def test_exact_prefixes_and_unit_length(encoder):
    source = ["İçerik karşılaştırması", "Tomorrow we will meet at the station."]
    pieces = [next(encoder.passages(text)) for text in source]
    for text, piece in zip(source, pieces, strict=True):
        assert piece.tokens == encoder.tokenizer.encode(encoder.model.passage_prefix + text).ids
    data = encoder.embed(pieces)
    assert data.dtype == np.float32 and data.shape == (2, encoder.dimensions)
    np.testing.assert_allclose(np.linalg.norm(data, axis=1), 1, atol=1e-6)
    assert encoder.query("Nerede buluşacağız?").shape == (encoder.dimensions,)


def test_long_unicode_inputs_have_overlapping_offsets_and_complete_tail(encoder):
    text = ("🔅İstanbul'da bu gece ılık. A small test. " * 900) + "Parçanın son cümlesi."
    pieces = list(encoder.passages(text))
    assert pieces[0].start == 0 and pieces[-1].end == len(text)
    assert len(pieces) > 10
    assert all(0 <= p.start < p.end <= len(text) and len(p.tokens) <= 512 for p in pieces)
    assert all(a.start < b.start < a.end for a, b in zip(pieces, pieces[1:], strict=False))


def test_semantic_search_reaches_last_passage(encoder, tmp_path: Path):
    store = Store(tmp_path, "sample")
    text = (
        ("The team played football on the grass. " * 105)
        + " "
        + ("Çevrimdışı erişim için raporları tek bir HTML dosyasında sakladık. " * 8)
    )
    store.record(source="a", session="s", key="long", topic="a", kind="progress", text=text)
    engine = SearchEngine(store, encoder=encoder)
    assert engine.index()["passages"] > 2
    result = engine.search("İnternet olmadan raporları nasıl açabilirim?", mode="semantic")
    assert len(result["matches"]) == 1
    passage = result["matches"][0]["passage"]
    assert passage["offset"] > 0
    assert "HTML" in store.read(1, passage["offset"], passage["end"] - passage["offset"])["text"]


def test_repeated_code_and_workspace_expansion_with_real_encoder(encoder, tmp_path):
    from contextlink.ranking import aliases

    store = Store(tmp_path, "labels")
    records = [
        "PR-131 ödeme servisinin yeni para birimi alanını ekledi.",
        "Saatlik grafik dersinin notlarını Arşiv klasörüne kaydettik.",
        "Günlük ders notlarını Özet klasöründe topladık.",
        "H1 videolarının kapak rengi mavi.",
        *(f"PR-131 belge {i} için kapak rengi mavi." for i in range(80)),
    ]
    with store.transaction(write=True) as db:
        for i, text in enumerate(records):
            store.append(
                db,
                source="fixture",
                session="test",
                key=str(i),
                kind="decision",
                topic="main",
                content=text,
                details={},
            )
    engine = SearchEngine(store, encoder=encoder)
    engine.index()
    result = engine.search("PR-131 ödeme servisinde hangi değişikliği getirdi?", limit=1)
    assert result["identifier_matches"] == 81
    assert result["matches"][0]["id"] == 1
    aliases(store, "set", "H1", "Saatlik grafik")
    result = engine.search("H1 dersinin notları hangi klasörde?", limit=1)
    assert result["mode"] == "hybrid" and result["matches"][0]["id"] == 2
