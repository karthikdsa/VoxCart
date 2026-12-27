import json
import math
import os
from collections import Counter
from datetime import date
from typing import Literal, TypedDict

from langgraph.graph import END, START, StateGraph
from pydantic import BaseModel, Field

from .knowledge import Metadata, embed, model, tokens


class Citation(BaseModel):
    policy_id: str
    version: int
    category: str
    clause: str
    source: str
    content: str
    conditions: str
    exceptions: str
    approval: str
    score: float = Field(ge=0)
    semantic: float
    keyword: float
    rank: int


class Evidence(BaseModel):
    status: Literal[
        "SUFFICIENT", "INSUFFICIENT_POLICY_EVIDENCE", "POLICY_CONFLICT", "SYSTEM_ERROR"
    ]
    clauses: list[Citation]


class Search(TypedDict, total=False):
    request: dict
    manifest: dict
    query: str
    candidates: dict
    semantic: dict
    keyword: dict
    ranking: list
    status: str
    evidence: dict


class Output(TypedDict):
    evidence: dict


def bm25(query, documents):
    counts = {key: Counter(tokens(doc)) for key, doc in documents.items()}
    n = len(counts)
    avg = sum(c.total() for c in counts.values()) / max(n, 1) or 1
    scores = dict.fromkeys(counts, 0.0)
    for word in set(tokens(query)):
        freq = sum(word in c for c in counts.values())
        idf = math.log(1 + (n - freq + 0.5) / (freq + 0.5))
        for key, c in counts.items():
            scores[key] += (
                idf * c[word] * 2.5 / (c[word] + 1.5 * (0.25 + 0.75 * c.total() / avg))
            )
    return scores


def rrf(*branches):
    scores = Counter()
    for branch in branches:
        for i, key in enumerate(sorted(branch, key=lambda k: (-branch[k], k)), 1):
            if branch[key] > 0:
                scores[key] += 1 / (60 + i)
    return scores.most_common()


def resolve(db, request):
    # Pick the newest effective version of each applicable policy before ranking.
    today = date.today()
    chosen = {}
    with db.transaction() as run:
        rows = run(
            "SELECT policy_id,version,source,checksum,metadata,profile FROM rag_documents WHERE active=1 ORDER BY version DESC"
        ).fetchall()
        for pid, version, source, digest, raw, profile in rows:
            meta = Metadata.model_validate_json(raw)
            if (
                meta.category not in request["categories"]
                or not meta.start <= today <= meta.end
            ):
                continue
            if (
                request["region"] not in meta.regions
                or request["product"] not in meta.products + ["*"]
                and "*" not in meta.products
            ):
                continue
            if profile.rsplit(":", 2)[0] != model():
                continue
            chosen.setdefault(pid, (version, source, digest, meta))
        results = {}
        for pid, (version, source, digest, meta) in chosen.items():
            for clause, part, body in run(
                "SELECT clause,part,content FROM rag_chunks WHERE policy_id=? AND version=? ORDER BY clause,part",
                pid,
                version,
            ):
                results[f"{pid}/{version}/{clause}/{part}"] = {
                    "policy_id": pid,
                    "version": version,
                    "clause": clause,
                    "part": part,
                    "source": source,
                    "digest": digest,
                    "meta": meta.model_dump(mode="json"),
                    "content": body,
                }
        return results


def vector_scores(db, query, candidates):
    if not candidates:
        return {}
    vec = embed([query])[0]
    pairs = sorted({(row["policy_id"], row["version"]) for row in candidates.values()})
    where = " OR ".join(["(c.policy_id=? AND c.version=?)"] * len(pairs))
    params = [value for pair in pairs for value in pair]
    field = "1 - (c.embedding <=> ?::vector)" if db.pg else "c.embedding"
    if db.pg:
        params.insert(0, json.dumps(vec))
    with db.transaction() as run:
        rows = run(
            f"SELECT c.policy_id,c.version,c.clause,c.part,{field} FROM rag_chunks c WHERE {where}",
            *params,
        )
        return {
            f"{pid}/{v}/{clause}/{part}": float(score)
            if db.pg
            else sum(a * b for a, b in zip(vec, json.loads(score), strict=True))
            / (math.hypot(*vec) * math.hypot(*json.loads(score)) or 1)
            for pid, v, clause, part, score in rows
        }


def policy_graph(db):
    def rewrite(s):
        req = s["request"]
        return {"query": " ".join([req["action"], *req["categories"], req["question"]])}

    def metadata(s):
        return {"candidates": resolve(db, s["request"])}

    def semantic(s):
        return {"semantic": vector_scores(db, s["query"], s["candidates"])}

    def keyword(s):
        return {
            "keyword": bm25(
                s["query"],
                {
                    key: r["meta"]["category"] + " " + r["content"]
                    for key, r in s["candidates"].items()
                },
            )
        }

    def fusion(s):
        ranked = rrf(s["keyword"], s["semantic"])
        if os.getenv("RERANK") == "1":
            ranked.sort(
                key=lambda pair: (
                    s["candidates"][pair[0]]["meta"]["category"]
                    != s["request"]["action"]
                )
            )
        seen = set()
        unique = []
        for key, score in ranked:
            row = s["candidates"][key]
            ident = (row["policy_id"], row["version"], row["clause"])
            if ident not in seen:
                seen.add(ident)
                unique.append((key, score))
        return {"ranking": unique[: max(1, int(os.getenv("TOP_K", "6")))]}

    def validate(s):
        cats = set()
        for row in s["candidates"].values():
            meta = row["meta"]
            rule = s["manifest"][meta["category"]]
            if (
                row["version"] != rule["version"]
                or row["policy_id"] != rule["id"]
                or row["digest"] != rule["digest"]
                or meta["terms"] != rule["terms"]
            ):
                return {"status": "POLICY_CONFLICT"}
        for key, _ in s["ranking"]:
            row = s["candidates"][key]
            cat = row["meta"]["category"]
            if row["clause"] == s["manifest"][cat]["clause"]:
                cats.add(cat)
        ok = cats and cats.issuperset(s["request"]["categories"])
        return {"status": "SUFFICIENT" if ok else "INSUFFICIENT_POLICY_EVIDENCE"}

    def extract(s):
        clauses = []
        for i, (key, score) in enumerate(s["ranking"], 1):
            row = s["candidates"][key]
            meta = row["meta"]
            # Suppress unreviewed text, even in the customer citation view.
            safe = s["status"] != "POLICY_CONFLICT"
            clauses.append(
                Citation(
                    policy_id=row["policy_id"],
                    version=row["version"],
                    category=meta["category"],
                    source=row["source"],
                    clause=row["clause"],
                    content=row["content"] if safe else "",
                    conditions=meta["conditions"] if safe else "",
                    exceptions=meta["exceptions"] if safe else "",
                    approval=meta["approval"] if safe else "",
                    score=score,
                    rank=i,
                    semantic=s["semantic"].get(key, 0),
                    keyword=s["keyword"].get(key, 0),
                )
            )
        return {"evidence": Evidence(status=s["status"], clauses=clauses).model_dump()}

    graph = StateGraph(Search, output_schema=Output)
    for node in [rewrite, metadata, semantic, keyword, fusion, validate, extract]:
        graph.add_node(node.__name__, node)
    graph.add_edge(START, "rewrite")
    graph.add_edge("rewrite", "metadata")
    for branch in ["semantic", "keyword"]:
        graph.add_edge("metadata", branch)
    graph.add_edge(["semantic", "keyword"], "fusion")
    graph.add_edge("fusion", "validate")
    graph.add_edge("validate", "extract")
    graph.add_edge("extract", END)
    return graph.compile()
