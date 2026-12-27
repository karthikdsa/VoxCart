"""Run labeled examples against an isolated, fresh SQLite database."""

import json
import os
import tempfile
from collections import defaultdict
from math import ceil
from pathlib import Path
from statistics import mean, median
from time import perf_counter

from voxcart.commerce import seed_examples
from voxcart.context import prepare
from voxcart.graph import build
from voxcart.knowledge import ROOT, ingest, model, rules
from voxcart.store import Store


def evaluate(db, cases):
    times = []
    metrics = defaultdict(list)
    misses = []
    expected_rules = {r["id"]: r for r in rules().values()}
    k = int(os.getenv("TOP_K", "6"))
    with db.saver() as saver:
        graph = build(db, saver, phase=2)
        for case in cases:
            tid = db.create("C1", "evaluation")
            start = perf_counter()
            s = graph.invoke(
                prepare("C1", case["text"]),
                {"configurable": {"thread_id": tid}},
                durability="sync",
            )
            times.append((perf_counter() - start) * 1000)
            d = s["decisions"][0]
            clauses = s["jobs"][0]["evidence"]["clauses"]
            retrieved = [c["policy_id"] for c in clauses[:k]]
            labels = set(case["policies"])
            hits = labels.intersection(retrieved)
            metrics["precision_at_k"].append(len(hits) / max(1, len(retrieved)))
            metrics["recall_at_k"].append(len(hits) / len(labels))
            metrics["mrr"].append(
                next((1 / i for i, p in enumerate(retrieved, 1) if p in labels), 0)
            )
            intent = d["intent"] == case["intent"]
            metrics["intent_accuracy"].append(intent)
            decision = d["status"] == case["status"]
            metrics["eligibility_accuracy"].append(decision)
            citations = {
                f"{pid} v{expected_rules[pid]['version']} / {expected_rules[pid]['clause']}"
                for pid in labels
            }
            cited = citations == set(d["references"]) and all(
                ref in s["history"][-1][1] for ref in citations
            )
            metrics["citation_accuracy"].append(cited)
            correct_money = True
            if "cents" in case:
                correct_money = (d["refund"] or {}).get("estimated", 0) == case["cents"]
                metrics["refund_accuracy"].append(correct_money)
            grounded = (
                cited
                and decision
                and correct_money
                and case["reason"] in d["reasons"]
                and s["jobs"][0]["evidence"]["status"] == "SUFFICIENT"
            )
            metrics["groundedness_proxy"].append(grounded)
            if not grounded or not intent:
                misses.append(case["text"])
    return {
        "cases": len(cases),
        "model": model(),
        "k": k,
        **{key: round(mean(scores), 4) for key, scores in metrics.items()},
        "p50_ms": round(median(times), 2),
        "p95_ms": round(sorted(times)[ceil(0.95 * len(times)) - 1], 2),
        "misses": misses,
    }


def main():
    cases = json.loads((ROOT / "evaluation/cases.json").read_text())
    with tempfile.TemporaryDirectory() as folder:
        db = Store(str(Path(folder) / "evaluation.sqlite"))
        db.setup()
        seed_examples(db)
        ingest(db)
        print(json.dumps(evaluate(db, cases), indent=2))


if __name__ == "__main__":
    main()
