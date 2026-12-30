"""Compare the three production modes on small, inspectable synthetic fixtures."""

import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from cases import (
    CHALLENGE_DOCUMENTS,
    CHALLENGE_QUERIES,
    CODE_QUERIES,
    CODES,
    CORRECTIONS,
    CROSS_LANGUAGE_DOCUMENTS,
    CROSS_LANGUAGE_QUERIES,
    DOCUMENTS,
    POOLED_DOCUMENTS,
    POOLED_QUERIES,
    QUERIES,
)

from contextlink.model import model_dir
from contextlink.search import SearchEngine, load_encoder
from contextlink.store import Store


def evaluate(encoder, records, questions, links, details):
    result = {"records": len(records), "queries": len(questions)}
    with TemporaryDirectory() as root:
        store = Store(Path(root), "example")
        for i, text in enumerate(records, 1):
            store.record(
                source="example",
                session="fixture",
                key=str(i),
                text=text,
                topic="demo",
                kind="correction" if i in links else "observation",
                references=links.get(i),
            )
        engine = SearchEngine(store, encoder=encoder)
        engine.index()
        for mode in ("lexical", "semantic", "hybrid"):
            top1 = top3 = 0
            errors = []
            for question, target in questions:
                response = engine.search(question, mode=mode, limit=3)
                assert response["mode"] == mode, response.get("fallback_reason")
                ids = [r["id"] for r in response["matches"]]
                top1 += ids[:1] == [target]
                top3 += target in ids
                if details and ids[:1] != [target]:
                    errors.append({"query": question, "expected": target, "found": ids})
            result[mode] = {"top1": top1, "top3": top3}
            if details:
                result[mode]["misses_at_1"] = errors
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--details", action="store_true")
    args = parser.parse_args()
    encoder = load_encoder(model_dir())
    for group, records, questions, links in (
        ("mixed", DOCUMENTS, QUERIES, CORRECTIONS),
        ("opposites", CHALLENGE_DOCUMENTS, CHALLENGE_QUERIES, {}),
        ("cross_language", CROSS_LANGUAGE_DOCUMENTS, CROSS_LANGUAGE_QUERIES, {}),
        ("identifiers", CODES, CODE_QUERIES, {}),
        ("pooled", POOLED_DOCUMENTS, POOLED_QUERIES, CORRECTIONS),
    ):
        print(
            json.dumps(
                {group: evaluate(encoder, records, questions, links, args.details)},
                ensure_ascii=False,
            )
        )
