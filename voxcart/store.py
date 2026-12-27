import json
import sqlite3
from contextlib import contextmanager
from datetime import UTC, date, datetime, timedelta
from uuid import uuid4

import psycopg
from langgraph.checkpoint.postgres import PostgresSaver
from langgraph.checkpoint.sqlite import SqliteSaver

CUSTOMERS = {"C1": "Maya Chen", "C2": "Jon Bell"}
PRODUCTS = {
    "jeans": ("Straight jeans", 84, ["S", "M", "L"]),
    "jacket": ("Field jacket", 145, ["M", "L"]),
    "tee": ("Everyday cotton tee", 32, ["S", "M", "L", "XL"]),
    "bag": ("Canvas weekender", 96, []),
    "cap": ("Ridge cap", 24, []),
    "shoe": ("Trail runner", 120, ["7", "8", "9", "10"]),
}
# Order number, customer, SKU, status, days since delivery, size
SEED = [
    ("1001", "C1", "tee", "Delivered", 5, "M"),
    ("1002", "C1", "bag", "Processing", None, ""),
    ("1003", "C1", "cap", "Shipped", None, ""),
    ("1004", "C1", "shoe", "Delivered", 42, "9"),
    ("1005", "C2", "shoe", "Delivered", 8, "8"),
    ("1006", "C2", "cap", "Processing", None, ""),
]


class Store:
    def __init__(self, url):
        self.url = url
        self.pg = url.startswith(("postgres://", "postgresql://"))

    @contextmanager
    def transaction(self, *, write=False):
        db = (
            psycopg.connect(self.url, connect_timeout=5)
            if self.pg
            else sqlite3.connect(self.url, timeout=15)
        )
        try:
            if not self.pg:
                db.execute("PRAGMA foreign_keys=ON")
                if write:
                    db.execute("BEGIN IMMEDIATE")
            with db:

                def run(sql, *args):
                    return db.execute(sql.replace("?", "%s") if self.pg else sql, args)

                yield run
        finally:
            db.close()

    def saver(self):
        return (PostgresSaver if self.pg else SqliteSaver).from_conn_string(self.url)

    def setup(self):
        with self.saver() as saver:
            saver.setup()
        with self.transaction() as run:
            run(
                "CREATE TABLE IF NOT EXISTS vc_orders (id TEXT PRIMARY KEY, customer TEXT, version INTEGER, body TEXT)"
            )
            run(
                "CREATE TABLE IF NOT EXISTS vc_threads (id TEXT PRIMARY KEY, customer TEXT, title TEXT, updated TEXT)"
            )
            run(
                "CREATE TABLE IF NOT EXISTS vc_receipts (id TEXT PRIMARY KEY, details TEXT)"
            )
            for oid, cid, sku, status, age, size in SEED:
                delivered = (
                    str(date.today() - timedelta(days=age)) if age is not None else None
                )
                body = {
                    "id": oid,
                    "sku": sku,
                    "status": status,
                    "delivered": delivered,
                    "size": size,
                    "address": "12 Cedar Lane",
                }
                run(
                    "INSERT INTO vc_orders VALUES (?,?,0,?) ON CONFLICT DO NOTHING",
                    oid,
                    cid,
                    json.dumps(body),
                )

    def orders(self, cid):
        with self.transaction() as run:
            return {
                oid: dict(json.loads(body), version=v)
                for oid, v, body in run(
                    "SELECT id,version,body FROM vc_orders WHERE customer=? ORDER BY id",
                    cid,
                )
            }

    def threads(self, cid):
        with self.transaction() as run:
            return dict(
                run(
                    "SELECT id,title FROM vc_threads WHERE customer=? ORDER BY updated DESC",
                    cid,
                ).fetchall()
            )

    def create(self, cid, title):
        tid = str(uuid4())
        with self.transaction() as run:
            run(
                "INSERT INTO vc_threads VALUES (?,?,?,?)",
                tid,
                cid,
                title[:48],
                datetime.now(UTC).isoformat(),
            )
        return tid

    def apply(self, cid, proposal):
        order = proposal["order"]
        with self.transaction() as run:
            changed = run(
                "UPDATE vc_orders SET body=?, version=version+1 WHERE customer=? AND id=? AND version=?",
                json.dumps(order),
                cid,
                order["id"],
                proposal["version"],
            ).rowcount
            if changed:
                run(
                    "INSERT INTO vc_receipts VALUES (?,?)",
                    proposal["id"],
                    json.dumps(
                        dict(
                            proposal,
                            customer=cid,
                            approved_at=datetime.now(UTC).isoformat(),
                        )
                    ),
                )
                return True
            # A restart can replay this node after the transaction has committed.
            return bool(
                run("SELECT id FROM vc_receipts WHERE id=?", proposal["id"]).fetchone()
            )
