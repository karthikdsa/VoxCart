"""One LangGraph thread per action. Business state is authoritative on replay."""

import logging
import sqlite3
from datetime import timedelta

import psycopg
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt
from openai import OpenAIError
from pydantic import BaseModel, Field

from .approval import WAITING, now, uid
from .ledger import audit, expire, lock, read


class ActionState(BaseModel):
    request_id: str
    request: dict = Field(default_factory=dict)
    status: str = ""


def approval_graph(db, saver):
    def sync(state: ActionState) -> dict:
        from .executor import execute

        rid = state.request_id
        with db.transaction() as run:
            r = read(run, rid)
        if r.status == "EXECUTION_PENDING":
            execute(db, rid)
            with db.transaction() as run:
                r = read(run, rid)
        return {"status": r.status, "request": r.model_dump(mode="json")}

    def wait(state: ActionState) -> dict:
        # Never interpret resume data as authority. Only persisted decisions count.
        interrupt(state.request)
        return {}

    g = StateGraph(ActionState)
    g.add_node("synchronize", sync)
    g.add_node("approval", wait)
    g.add_edge(START, "synchronize")
    g.add_conditional_edges(
        "synchronize", lambda s: "approval" if s.status in WAITING else END
    )
    g.add_edge("approval", "synchronize")
    return g.compile(checkpointer=saver)


def process(db, rid):
    owner = uid()
    with db.transaction(write=True) as run:
        r = lock(db, run, rid)
        expire(run, r)
        row = run(
            """UPDATE approval_outbox SET owner=?,lease_until=? WHERE request_id=? AND generation>processed
              AND (lease_until IS NULL OR lease_until<?) RETURNING generation""",
            owner,
            (now() + timedelta(minutes=2)).isoformat(),
            rid,
            now().isoformat(),
        ).fetchone()
        if not row:
            return
        generation = row[0]
    config = {"configurable": {"thread_id": r.thread_id}}
    try:
        with db.saver() as saver:
            graph = approval_graph(db, saver)
            snapshot = graph.get_state(config)
            if snapshot.interrupts:
                current = snapshot.interrupts[0]
                if current.value["id"] != rid:
                    raise ValueError("Mismatched checkpoint")
                if (
                    current.value["version"] == r.version
                    and current.value["status"] == r.status
                ):
                    data = False
                else:
                    data = Command(resume={current.id: {"generation": generation}})
            elif snapshot.next:
                data = None
            else:
                # A missing checkpoint can be rebuilt from the durable request.
                data = {"request_id": rid}
            if data is not False:
                if snapshot.interrupts or snapshot.next:
                    with db.transaction(write=True) as run:
                        audit(run, r, "WORKFLOW_RESUMED", generation=generation)
                graph.invoke(data, config, durability="sync")
            final = graph.get_state(config)
            with db.transaction(write=True) as run:
                latest = lock(db, run, rid)
                if final.interrupts:
                    audit(
                        run,
                        latest,
                        "WORKFLOW_INTERRUPTED",
                        interrupt_id=final.interrupts[0].id,
                    )
                if (
                    final.values["status"] == latest.status
                    and final.values["request"]["version"] == latest.version
                ):
                    run(
                        "UPDATE approval_outbox SET processed=? WHERE request_id=? AND owner=?",
                        generation,
                        rid,
                        owner,
                    )
    finally:
        with db.transaction(write=True) as run:
            run(
                "UPDATE approval_outbox SET owner=NULL,lease_until=NULL WHERE request_id=? AND owner=?",
                rid,
                owner,
            )


def recover(db):
    with db.transaction() as run:
        ids = run(
            """SELECT a.id FROM approval_requests a JOIN approval_outbox o ON a.id=o.request_id
            WHERE o.generation>o.processed OR (a.expires_at<=? AND a.status IN
            ('CUSTOMER_CONFIRMATION_PENDING','PENDING_APPROVAL','IN_REVIEW','ADDITIONAL_INFORMATION_REQUIRED','EXECUTION_PENDING'))""",
            now().isoformat(),
        ).fetchall()
    failures = []
    for (rid,) in ids:
        try:
            process(db, rid)
        except (
            RuntimeError,
            ValueError,
            KeyError,
            OSError,
            sqlite3.Error,
            psycopg.Error,
            OpenAIError,
        ) as exc:
            logging.getLogger(__name__).warning(
                "Pending recovery %s %s", rid, type(exc).__name__
            )
            failures.append(rid)
    return failures
