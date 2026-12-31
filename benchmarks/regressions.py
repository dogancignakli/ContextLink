"""Rank labels and repeated identifiers on inspectable synthetic evidence."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory

from cases import CODE_QUERIES, CODES
from scale import percentiles

from contextlink import ranking
from contextlink.model import model_dir
from contextlink.search import SearchEngine, load_encoder
from contextlink.store import Store


def fixture(home, name, records, encoder):
    store = Store(home, name)
    with store.transaction(write=True) as db:
        for i, text in enumerate(records, 1):
            store.append(
                db,
                source="fixture",
                session="sample",
                key=str(i),
                topic="main",
                kind="observation",
                content=text,
                details={},
            )
    engine = SearchEngine(store, encoder=encoder)
    engine.index()
    return engine


def rank(engine, question, target):
    offset = 0
    while True:
        result = engine.search(question, limit=30, offset=offset)
        assert result["mode"] == "hybrid"
        for i, row in enumerate(result["matches"], offset + 1):
            if row["id"] == target:
                return i
        offset = result["next_offset"]
        if offset is None:
            return None


def labels(home, encoder):
    sections = [
        "giriş",
        "tanıtım",
        "kapanış",
        "uygulama",
        "soru-cevap",
        "ilk bölüm",
        "ikinci bölüm",
        "son bölüm",
    ]
    changes = [
        "ses düzeyi düşük",
        "altyazı hazır",
        "kapak rengi mavi",
        "başlık güncel",
        "afiş onaylandı",
        "görsel değişti",
        "bağlantı yenilendi",
        "yükleme tamam",
        "süre kısaldı",
        "kaynak eklendi",
        "konuşmacı değişti",
        "örnek seçildi",
    ]
    decoys = [f"H1 {s}, {c}." for s in sections for c in changes]
    answer = "Saatlik grafik (H1) dersinin notlarını Arşiv klasörüne kaydettik."
    unmarked = answer.replace(" (H1)", "")
    question = "H1 dersinin notları hangi klasörde?"
    sets = [
        (
            "ambiguous",
            [
                "H1 videolarının kapak rengi mavi.",
                unmarked,
                "Günlük ders notlarını Özet klasöründe topladık.",
            ],
            2,
        ),
        ("shared-65", [answer, *decoys[:64]], 1),
        ("shared-97", [answer, *decoys], 1),
        ("expansion-97", [unmarked, *decoys], 1),
        ("identifier-97", [s.replace("H1", "PR-131") for s in [answer, *decoys]], 1),
    ]
    results = {}
    for name, records, target in sets:
        engine = fixture(home, name, records, encoder)
        prompt = question.replace("H1", "PR-131") if name.startswith("identifier") else question
        results[name] = {"rank": rank(engine, prompt, target)}
        # The same script also runs on the previous revision, which lacks aliases.
        if name in {"ambiguous", "expansion-97"} and hasattr(ranking, "aliases"):
            ranking.aliases(engine.store, "set", "h1", "Saatlik grafik")
            results[name]["alias_rank"] = rank(engine, prompt, target)
        engine.close()
    return results


def pull_requests(home, encoder, *, repeated):
    notes = [
        "kayıt açıldı",
        "istek atandı",
        "test yapıldı",
        "geri bildirim alındı",
        "inceleme tamamlandı",
        "örnek güncellendi",
        "paket oluşturuldu",
        "sürüm yayınlandı",
    ]
    records = list(CODES)
    if repeated:
        records.extend(f"{code} {note}." for note in notes for code, _ in CODE_QUERIES)
    engine = fixture(home, "repeated" if repeated else "unique", records, encoder)
    prompts = [
        "Hangi işlem {} numaralı değişiklikle yapıldı?",
        "{} için ne değişmişti?",
        "{} ödeme servisinde hangi değişikliği getirdi?",
        "What was the payment service change in {}?",
    ]
    results = []
    for template in prompts:
        samples = []
        correct = detail = top3 = 0
        for code, original in CODE_QUERIES:
            response = engine.search(template.format(code), limit=3, explain=True)
            assert response["mode"] == "hybrid"
            samples.append(response["timing_ms"]["total"])
            matches = response["matches"]
            correct += matches[0]["text"].split()[0] == code
            detail += matches[0]["id"] == original
            top3 += any(m["id"] == original for m in matches)
        results.append(
            dict(
                prompt=template,
                queries=len(samples),
                correct_code=correct,
                detail_top1=detail,
                detail_top3=top3,
                **percentiles(samples),
            )
        )
    engine.close()
    return results


if __name__ == "__main__":
    with TemporaryDirectory() as folder:
        encoder = load_encoder(model_dir())
        root = Path(folder)
        print(
            json.dumps(
                {
                    "labels": labels(root, encoder),
                    "unique": pull_requests(root, encoder, repeated=False),
                    "repeated": pull_requests(root, encoder, repeated=True),
                },
                ensure_ascii=False,
                indent=2,
            )
        )
