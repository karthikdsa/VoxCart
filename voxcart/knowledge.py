"""Policy sources are data. Only reviewed digests in the rule manifest are trusted."""

import argparse
import hashlib
import json
import math
import os
import re
from datetime import UTC, date, datetime
from pathlib import Path
from uuid import uuid4

from dotenv import load_dotenv
from openai import OpenAI
from pydantic import BaseModel, Field, model_validator

from .store import Store

ROOT = Path(__file__).resolve().parents[1]


def rules():
    return json.loads(
        Path(os.getenv("RULES_FILE", ROOT / "config/rules.json")).read_text(
            encoding="utf-8-sig"
        )
    )


def migrate(db):
    sql = (ROOT / "migrations/002_policy.sql").read_text()
    with db.transaction() as run:
        for statement in sql.split(";"):
            if not statement.strip() or (not db.pg and "CREATE EXTENSION" in statement):
                continue
            run(
                statement
                if db.pg
                else statement.replace("embedding vector", "embedding text")
            )


class Metadata(BaseModel):
    id: str = Field(pattern=r"^[A-Z0-9_-]+$")
    version: int = Field(gt=0)
    category: str
    start: date
    end: date
    regions: list[str]
    products: list[str]
    conditions: str
    exceptions: str
    approval: str
    terms: dict

    @model_validator(mode="after")
    def interval(self):
        if self.end < self.start:
            raise ValueError("Reversed effective interval")
        return self


def load_source(path):
    if path.suffix.lower() == ".pdf":
        from pypdf import PdfReader

        raw = "\n".join(page.extract_text() or "" for page in PdfReader(path).pages)
    else:
        raw = path.read_text(encoding="utf-8-sig")
    raw = raw.replace("\r\n", "\n").strip()
    if path.suffix.lower() == ".json":
        data = json.loads(raw)
        meta, body = data["metadata"], data["content"]
    elif raw.startswith("---"):
        _, header, body = raw.split("---", 2)
        meta = json.loads(header)
    else:
        meta = json.loads(
            path.with_suffix(path.suffix + ".meta").read_text(encoding="utf-8-sig")
        )
        body = raw
        raw = json.dumps(meta, sort_keys=True) + raw
    if not body.strip():
        raise ValueError(f"Empty document {path.name}")
    return (
        Metadata.model_validate(meta),
        body.strip(),
        hashlib.sha256(raw.encode()).hexdigest(),
    )


def chunks(body, size, overlap):
    if not 0 <= overlap < size:
        raise ValueError("Require 0 <= overlap < chunk size")
    for index, section in enumerate(re.split(r"(?m)(?=^#{1,6} )", body.strip())):
        if not section.strip():
            continue
        heading = re.match(r"^#+\s+(\S+)", section)
        clause = heading[1] if heading else f"section-{index}"
        words = section.split()
        for part, start in enumerate(range(0, len(words), size - overlap)):
            yield clause, part, " ".join(words[start : start + size])
            if start + size >= len(words):
                break


def tokens(text):
    synonyms = {
        "returns": "return",
        "sendback": "return",
        "repayment": "refund",
        "reimburse": "refund",
        "swap": "exchange",
        "broken": "damage",
        "damaged": "damage",
        "cancellation": "cancel",
        "delivery": "shipping",
        "exchanges": "exchange",
        "refunds": "refund",
    }
    return [synonyms.get(t, t) for t in re.findall(r"[a-z0-9]+", text.lower())]


def model():
    return os.getenv("EMBEDDING_MODEL", "local")


def embed(texts):
    if model() != "local":
        client = OpenAI(timeout=float(os.getenv("MODEL_TIMEOUT", "12")), max_retries=2)
        return [
            row.embedding
            for i in range(0, len(texts), 64)
            for row in client.embeddings.create(
                model=model(), input=texts[i : i + 64]
            ).data
        ]
    # Deterministic offline feature hashing for tests and local demos.
    result = []
    for text in texts:
        vector = [0] * 512
        for word in tokens(text):
            vector[
                int.from_bytes(hashlib.sha256(word.encode()).digest()[:2]) % 512
            ] += 1
        length = math.hypot(*vector) or 1
        result.append([x / length for x in vector])
    return result


def ingest(db, directory=None, reindex=False):
    migrate(db)
    directory = Path(directory or os.getenv("POLICY_DIR", ROOT / "policies"))
    size = int(os.getenv("CHUNK_SIZE", "180"))
    overlap = int(os.getenv("CHUNK_OVERLAP", "20"))
    profile = f"{model()}:{size}:{overlap}"
    if not directory.is_dir():
        raise FileNotFoundError(directory)
    with db.transaction() as run:
        existing = {
            (i, v): (digest, prof, source)
            for i, v, digest, prof, source in run(
                "SELECT policy_id,version,checksum,profile,source FROM rag_documents WHERE active=1"
            )
        }
    seen = set()
    changes = []
    for path in sorted(directory.rglob("*")):
        if path.suffix.lower() not in {".md", ".txt", ".json", ".pdf"}:
            continue
        meta, body, digest = load_source(path)
        source = path.relative_to(directory).as_posix()
        key = (meta.id, meta.version)
        if key in seen:
            raise ValueError(f"Duplicate policy/version {key}")
        seen.add(key)
        if not reindex and existing.get(key) == (digest, profile, source):
            continue
        parts = list(chunks(body, size, overlap))
        vectors = embed([meta.category + " " + part[2] for part in parts])
        changes.append(
            (
                key,
                source,
                digest,
                meta.model_dump_json(),
                list(zip(parts, vectors, strict=True)),
            )
        )
    report = {
        "indexed": len(changes),
        "skipped": len(seen) - len(changes),
        "retired": len(existing.keys() - seen),
        "model": model(),
    }
    with db.transaction() as run:
        for key in existing.keys() - seen:
            run(
                "UPDATE rag_documents SET active=0 WHERE policy_id=? AND version=?",
                *key,
            )
        for key, source, digest, meta, parts in changes:
            run("DELETE FROM rag_chunks WHERE policy_id=? AND version=?", *key)
            run(
                """INSERT INTO rag_documents VALUES (?,?,?,?,?,?,1)
                ON CONFLICT(policy_id,version) DO UPDATE SET source=excluded.source,
                checksum=excluded.checksum,profile=excluded.profile,metadata=excluded.metadata,active=1""",
                *key,
                source,
                digest,
                profile,
                meta,
            )
            insert = (
                "INSERT INTO rag_chunks VALUES (?,?,?,?,?,"
                + ("?::vector" if db.pg else "?")
                + ")"
            )
            for (clause, part, content), vector in parts:
                run(insert, *key, clause, part, content, json.dumps(vector))
        run(
            "INSERT INTO rag_ingestions VALUES (?,?,?)",
            str(uuid4()),
            datetime.now(UTC).isoformat(),
            json.dumps(report),
        )
    return report


def main():
    load_dotenv()
    parser = argparse.ArgumentParser()
    parser.add_argument("--directory")
    parser.add_argument("--reindex", action="store_true")
    args = parser.parse_args()
    db = Store(os.getenv("DATABASE_URL") or "voxcart.sqlite")
    db.setup()
    print(json.dumps(ingest(db, args.directory, args.reindex)))


if __name__ == "__main__":
    main()
