import threading
from concurrent.futures import ThreadPoolExecutor

import numpy as np
import pytest

from contextlink.backup import backup, restore
from contextlink.encoder import Passage
from contextlink.model import Unavailable
from contextlink.ranking import fuse, identifiers, with_corrections
from contextlink.search import SearchEngine
from contextlink.store import Store
from contextlink.vectors import state, verify_cache


class Scripted:
    """Predetermined geometry tests search policy separately from model accuracy."""

    dimensions = 2
    key = "fixture-v1"

    def __init__(self):
        self.encoded = 0

    def passages(self, text):
        start = 0
        for chunk in text.split("|"):
            axis = int("different" in chunk)
            yield Passage(start, start + len(chunk), [axis])
            start += len(chunk) + 1

    def embed(self, passages):
        self.encoded += len(passages)
        return np.eye(2, dtype=np.float32)[[p.tokens[0] for p in passages]]

    def query(self, text):
        return np.array([1, 0], dtype=np.float32)


def note(store, text, key, kind="observation", references=None, topic="main"):
    return store.record(
        source="test",
        session="s",
        key=str(key),
        topic=topic,
        kind=kind,
        text=text,
        references=references,
    )["id"]


@pytest.fixture
def store(tmp_path):
    return Store(tmp_path, "lab")


def ids(result):
    return [item["id"] for item in result["matches"]]


def test_strict_lexical_without_model_and_explicit_fallback(store, tmp_path, monkeypatch):
    note(store, "Aydınlık ve Işık", "1")
    note(store, "Başka bir ad", "2", "correction", [1])
    engine = SearchEngine(store, directory=tmp_path / "missing")
    monkeypatch.setattr(
        "contextlink.model.urlopen", lambda *a, **k: pytest.fail("network in search")
    )
    direct = engine.search("isik", mode="lexical")
    assert ids(direct) == [1]
    assert direct["matches"][0]["corrections"] == [2]
    assert "timing_ms" not in direct
    result = engine.search("ışık", explain=True)
    assert result["mode"] == "lexical" and result["requested_mode"] == "hybrid"
    assert "model fetch" in result["fallback_reason"]
    assert result["matches"][0]["ranking"] == {"lexical_rank": 1}
    assert not engine.search("ışık OR *", mode="lexical")["matches"]
    assert not (tmp_path / "missing").exists()
    with pytest.raises(Unavailable, match="model fetch"):
        engine.search("isik", mode="semantic")


@pytest.mark.parametrize(
    "kwargs",
    [
        {"query": "!!!"},
        {"query": "a " * 25},
        {"query": "a" * 501},
        {"query": "x", "limit": 0},
        {"query": "x", "mode": "all"},
        {"query": "x", "offset": -1},
        {"query": "x", "topic": ""},
    ],
)
def test_validate_before_loading_model(store, kwargs):
    engine = SearchEngine(store)
    with pytest.raises(ValueError):
        engine.search(**kwargs)
    assert engine.encoder is None


def test_literal_code_and_missing_identifier_are_explicit(store):
    for i in range(80):
        note(store, f"PR-{1000 + i} görev" + (" different" if not i else ""), i)
    engine = SearchEngine(store, encoder=Scripted())
    engine.index()
    q = "PR-1000 hakkında hangi kararı aldık?"
    assert 1 not in ids(engine.search(q, mode="semantic", limit=10))
    result = engine.search(q, limit=2, explain=True)
    assert result["matches"][0]["id"] == 1
    assert result["matches"][0]["ranking"]["identifier_match"]
    assert result["matches"][0]["ranking"]["semantic_rank"] is None
    assert result["window_full"]
    assert engine.search("PR-3333")["identifier_not_found"]
    assert identifiers("AB_841, ver.2 ve tema") == ["ab 841", "ver 2"]


def test_dense_best_passage_links_to_source_and_topic_isolation(store):
    start = "different " + "z" * 600
    note(store, start + "|aranan sonuç", 1, topic="one")
    note(store, "irrelevant", 2, topic="two")
    engine = SearchEngine(store, encoder=Scripted())
    result = engine.search("sorgu", topic="one", explain=True)
    assert ids(result) == [1]
    piece = result["matches"][0]["passage"]
    assert piece["text"] == "aranan sonuç"
    assert store.read(1, piece["offset"])["text"] == piece["text"]
    assert result["matches"][0]["ranking"]["cosine"] == 1
    assert ids(engine.search("sorgu", topic="absent")) == []
    assert ids(engine.search("irrelevant", topic="two")) == [2]


def test_corrections_precede_sources_only_in_hybrid_with_stable_paging(store):
    note(store, "Sürüm PR-111", 1)
    note(store, "different salı", 2, "correction", [1])
    note(store, "different çarşamba", 3, "correction", [2])
    with pytest.raises(ValueError, match="same topic"):
        note(store, "different belgeler", 4, "correction", [1], topic="other")
    engine = SearchEngine(store, encoder=Scripted())
    assert ids(engine.search("PR-111", mode="lexical", topic="main")) == [1]
    assert ids(engine.search("PR-111", mode="semantic", topic="main"))[0] == 1
    first = engine.search("PR-111", topic="main", limit=1)
    assert ids(first) == [3] and first["next_offset"] == 1
    second = engine.search("PR-111", topic="main", limit=2, offset=first["next_offset"])
    assert ids(second) == [2, 1] and second["next_offset"] is None
    assert second["matches"][1]["corrections"] == [2]
    assert with_corrections([1, 2, 3], {1: [3, 2], 2: [4], 3: [4]}) == [4, 3, 2, 1]
    assert store.read(1)["text"] == "Sürüm PR-111"


def test_no_links_stays_ambiguous_and_two_prefixes_can_break_tie(store):
    note(store, "Lokantada yemekler hazır", 1)
    note(store, "Evde yemek var", 2)
    engine = SearchEngine(store, encoder=Scripted())
    answer = engine.search("lokantanın yemeği nasıldı", explain=True)
    assert answer["close_candidates"] == [2, 1]
    assert ids(answer) == [1, 2]
    assert answer["matches"][0]["ranking"]["shared_prefixes"] == 2
    assert ids(engine.search("lokantaların durumu")) == [2, 1]
    assert ids(engine.search("lokantanın yemeği nasıldı", mode="semantic")) == [2, 1]


def test_rrf_has_one_vote_per_method_and_correct_one_based_scores():
    result = fuse([1, 2], [2, 3], set())
    assert list(result) == [2, 1, 3]
    assert result[2].score == pytest.approx(1 / 62 + 1 / 61)
    assert list(fuse([1, 2], [2, 3], {1}))[0] == 1


def test_multiple_clients_reuse_cache_and_read_only_tail_is_private(store):
    a, b = Scripted(), Scripted()
    writer = SearchEngine(store, encoder=a)
    reader = SearchEngine(Store(store.path.parent, "lab"), encoder=b, read_only=True)
    note(store, "first", 1)
    assert writer.search("first")["through"] == 1
    assert reader.search("first")["through"] == 1
    assert a.encoded == 1 and b.encoded == 0
    for i in range(2, 6):
        note(store, f"record {i}", i)
        assert reader.search("record")["through"] == i
        assert b.encoded == i - 1
    assert reader.index(status=True)["pending_events"] == 4
    with pytest.raises(ValueError, match="Read-only"):
        reader.index()
    writer.search("record")
    assert reader.index(status=True)["pending_events"] == 0
    reader.search("record")
    assert b.encoded == 4 and a.encoded == 5
    assert writer.index()["passages"] == 5 and a.encoded == 5


def test_mcp_background_build_cannot_hide_newest_text(store):
    started = threading.Event()
    release = threading.Event()

    class Slow(Scripted):
        def embed(self, passages):
            started.set()
            assert release.wait(5)
            return super().embed(passages)

    note(store, "archived " + "x" * 17000, 1)
    engine = SearchEngine(store, encoder=Slow(), background=True)
    try:
        first = engine.search("archived")
        assert "background" in first["fallback_reason"] and ids(first) == [1]
        assert started.wait(5)
        note(store, "latest", 2)
        assert ids(engine.search("latest")) == [2]
        assert engine.search("latest")["mode"] == "lexical"
        release.set()
        assert engine.job.result(timeout=5).through == 1
        ready = engine.search("latest")
        assert ready["mode"] == "hybrid" and ready["through"] == 2
        assert ids(ready)[0] == 2
    finally:
        release.set()
        engine.close()


def test_partial_and_damaged_indexes_are_never_silently_used(store):
    engine = SearchEngine(store, encoder=Scripted())
    note(store, "a" * 17000 + " keyword", 1)
    response = engine.search("keyword")
    assert "index" in response["fallback_reason"] and ids(response) == [1]
    engine.index()
    with store.transaction(write=True) as db:
        db.execute("UPDATE vector_blocks SET total=9223372036854775807")
    with store.transaction() as db, pytest.raises(Unavailable, match="rebuild"):
        verify_cache(db)
    bad = engine.search("keyword")
    assert bad["mode"] == "lexical" and "rebuild" in bad["fallback_reason"]
    engine.index(rebuild=True)
    assert engine.search("keyword")["mode"] == "hybrid"


def test_indexed_snapshot_restores_into_a_distinct_space(store, tmp_path):
    note(store, "evidence", 1)
    engine = SearchEngine(store, encoder=Scripted())
    engine.index()
    snapshot = tmp_path / "test.db"
    backup(tmp_path, "lab", snapshot)
    restore(tmp_path, "restored", snapshot)
    note(store, "newer", 2)
    other = SearchEngine(Store(tmp_path, "restored"), encoder=Scripted())
    assert ids(other.search("evidence")) == [1]
    assert other.encoder.encoded == 0
    assert ids(engine.search("newer"))[0] == 2
    with other.store.transaction() as db:
        assert state(db).through == 1


def test_concurrent_searches_share_one_encoder_batch(store):
    for i in range(12):
        note(store, f"kayıt {i}", i)
    engine = SearchEngine(store, encoder=Scripted())
    with ThreadPoolExecutor(5) as pool:
        results = list(pool.map(engine.search, ["kayıt"] * 10))
    assert all(r["mode"] == "hybrid" and ids(r) == ids(results[0]) for r in results)
    assert engine.encoder.encoded == 12


def test_append_during_inference_does_not_mix_read_boundaries(store):
    class AppendOnce(Scripted):
        wrote = False

        def embed(self, passages):
            if not self.wrote:
                note(store, "newword", 2)
                self.wrote = True
            return super().embed(passages)

    note(store, "first", 1)
    engine = SearchEngine(store, encoder=AppendOnce())
    first = engine.search("newword")
    assert ids(first) == [1] and first["mode"] == "hybrid" and first["through"] == 1
    assert "text" not in first["matches"][0]["passage"]
    current = engine.search("newword")
    assert current["through"] == 2 and current["matches"][0]["id"] == 2
    assert current["matches"][0]["via"] == ["lexical", "semantic"]


def test_missing_model_degrades_in_steps_without_leaking_metadata(store, tmp_path):
    engine = SearchEngine(store, directory=tmp_path / "absent")
    note(store, "Raporlama servisini kapattık.", 1)
    note(store, "Raporlama durumu", 2)
    assert not ids(engine.search("raporlama servisi", mode="lexical"))
    result = engine.search("raporlama servisi", limit=1)
    assert result["lexical_strategy"] == "prefix" and ids(result) == [1]
    assert ids(engine.search("raporlama servisi", limit=1, offset=1)) == []
    partial = engine.search("raporlama tarihçesi")
    assert partial["lexical_strategy"] == "partial" and set(ids(partial)) == {1, 2}
    assert not ids(engine.search("references"))
    assert not ids(engine.search("PR-404 raporlama"))
    note(store, "PR-404 raporlama servisi", 3)
    assert ids(engine.search("PR-404 için ne değişti?")) == [3]
    assert ids(engine.search("raporlama servisi")) == [3]
    assert engine.search("raporlama servisi")["lexical_strategy"] == "exact"


def test_common_labels_are_not_identifiers_and_semantic_accepts_long_questions(store):
    assert identifiers("H1 h4 mp3 V2 bge-m3") == []
    assert identifiers("PR-123, PR-123, RFC.8021") == ["pr 123", "rfc 8021"]
    note(store, "H1 cover different", 1)
    note(store, "hourly report", 2)
    engine = SearchEngine(store, encoder=Scripted())
    reply = engine.search("H1 details?", explain=True)
    assert ids(reply)[0] == 2 and "identifier_not_found" not in reply
    assert ids(engine.search("report " * 30, mode="semantic"))[0] == 2


def test_scoped_candidates_are_selected_before_top_k_even_outside_global_window(store):
    class CaptureQuery(Scripted):
        def query(self, text):
            self.question = text
            return super().query(text)

    encoder = CaptureQuery()
    note(store, "PR-207 entire explanation of the change in this service", 1)
    for i in range(2, 100):
        note(store, "PR-207 different", i)
    for i in range(100, 200):
        note(store, "unrelated but semantically close", i)
    note(store, "PR-207 ignored", 200, topic="other")
    engine = SearchEngine(store, encoder=encoder)
    engine.index()
    question = "PR-207 why?"
    assert 1 not in ids(engine.search(question, topic="main", mode="semantic"))
    response = engine.search(question, topic="main", explain=True)
    assert encoder.question == "why?"
    assert response["identifier_matches"] == 99 and ids(response)[0] == 1
    assert all(i < 100 for i in ids(response))
    ranking = response["matches"][0]["ranking"]
    assert ranking["identifier_match"] and ranking["rrf"] is None
    assert response["window_full"]
    assert ids(engine.search(question, topic="other")) == [200]


def test_aliases_have_one_pass_exact_tokens_and_only_one_workspace(store, tmp_path):
    from contextlink.ranking import aliases, expand

    aliases(store, "set", "H1", "hourly report")
    aliases(store, "set", "hourly", "recursive")
    with store.transaction() as db:
        assert expand(db, "H1, h1. H10") == "hourly report, hourly report. H10"
    with Store(tmp_path, "private").transaction() as db:
        assert expand(db, "H1") == "H1"
    note(store, "hourly report", 1)
    note(store, "H1 cover", 2)
    engine = SearchEngine(store, directory=tmp_path / "absent")
    assert ids(engine.search("H1")) == [1]
    assert ids(engine.search("H1", mode="lexical")) == [2]
    assert store.read(2)["text"] == "H1 cover"
    aliases(store, "remove", "h1")
    assert ids(engine.search("H1")) == [2]
    with pytest.raises(ValueError, match="one word"):
        aliases(store, "set", "two words", "sample")


def test_idle_unload_keeps_persisted_index_and_close_cancels_timer(store, monkeypatch):
    created = []

    def loader(*args):
        created.append(Scripted())
        return created[-1]

    monkeypatch.setattr("contextlink.search.load_encoder", loader)
    note(store, "test work", 1)
    engine = SearchEngine(store, idle_seconds=60)
    try:
        assert ids(engine.search("work")) == [1]
        assert engine.timer is not None and engine.encoder is created[0]
        engine.timer.cancel()
        engine.last_use -= 61
        engine._expire()
        assert engine.encoder is None and engine.matrix is None
        assert ids(engine.search("work")) == [1]
        assert len(created) == 2 and created[1].encoded == 0
    finally:
        engine.close()
    assert engine.timer is None
