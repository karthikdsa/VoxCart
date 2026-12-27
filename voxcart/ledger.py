"""Transactional approval ledger, event history and durable resume signals."""

import json
from datetime import datetime

from .approval import (
    TRANSITIONS,
    WAITING,
    ApprovalRequest,
    Controls,
    authorize,
    now,
    uid,
)
from .knowledge import ROOT, rules


def setup(db):
    script = (ROOT / "migrations/003_approvals.sql").read_text(encoding="utf-8-sig")
    with db.transaction(write=True) as run:
        for stmt in script.split(";"):
            if stmt.strip():
                run(stmt)
        run(
            "INSERT INTO approval_controls VALUES (1,?) ON CONFLICT DO NOTHING",
            Controls(versions=versions()).model_dump_json(),
        )
        if db.pg:
            run("""CREATE OR REPLACE FUNCTION vc_immutable() RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN RAISE EXCEPTION 'Append-only audit log'; END; $$""")
            run("""CREATE OR REPLACE TRIGGER immutable_audit BEFORE UPDATE OR DELETE OR TRUNCATE ON audit_events
            FOR EACH STATEMENT EXECUTE FUNCTION vc_immutable()""")
        else:
            for op in ("UPDATE", "DELETE"):
                run(f"""CREATE TRIGGER IF NOT EXISTS immutable_{op} BEFORE {op} ON audit_events
                BEGIN SELECT RAISE(ABORT,'Append-only audit log'); END""")


def versions():
    return {k: v["version"] for k, v in rules().items()}


def controls(run):
    return Controls.model_validate_json(
        run("SELECT body FROM approval_controls WHERE id=1").fetchone()[0]
    )


def configure(db, user, expected, **changes):
    authorize(user, "ADMIN")
    with db.transaction(write=True) as run:
        current = controls(run)
        if current.revision != expected:
            raise ValueError("Configuration changed")
        new = Controls.model_validate(
            {
                **current.model_dump(),
                **changes,
                "revision": expected + 1,
                "versions": versions(),
            }
        )
        if not run(
            "UPDATE approval_controls SET body=? WHERE id=1 AND body=?",
            new.model_dump_json(),
            current.model_dump_json(),
        ).rowcount:
            raise ValueError("Configuration changed")
        run(
            "INSERT INTO audit_events(id,event,at,actor_type,actor_id,metadata) VALUES (?,?,?,?,?,?)",
            uid(),
            "CONFIG_CHANGED",
            now().isoformat(),
            user.role,
            user.id,
            new.model_dump_json(),
        )


def read(run, rid):
    row = run("SELECT body FROM approval_requests WHERE id=?", rid).fetchone()
    if not row:
        raise PermissionError("Unknown request")
    return ApprovalRequest.model_validate_json(row[0])


def lock(db, run, rid):
    if db.pg:
        run("SELECT id FROM approval_requests WHERE id=? FOR UPDATE", rid)
    return read(run, rid)


def save(run, r):
    run(
        "UPDATE approval_requests SET version=?,status=?,execution_status=?,assigned=?,priority=?,body=? WHERE id=?",
        r.version,
        r.status,
        r.execution_status,
        r.assigned,
        r.priority,
        r.model_dump_json(),
        r.id,
    )


def enqueue(run, r):
    run(
        """INSERT INTO approval_outbox(request_id,generation) VALUES (?,1)
        ON CONFLICT(request_id) DO UPDATE SET generation=approval_outbox.generation+1""",
        r.id,
    )


def audit(run, r, event, user=None, previous=None, error=None, **meta):
    run(
        "INSERT INTO audit_events VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        uid(),
        event,
        now().isoformat(),
        user.role if user else "SYSTEM",
        user.id if user else "workflow",
        r.correlation_id,
        r.thread_id,
        r.id,
        r.order_id,
        r.reference,
        previous or r.status,
        r.status,
        r.policy_version,
        json.dumps(dict(meta, version=r.version)),
        error,
    )


def notify(run, r):
    for channel in ("IN_APP", "SIMULATED_EMAIL"):
        run(
            "INSERT INTO notification_events VALUES (?,?,?,?,?,?,?) ON CONFLICT DO NOTHING",
            uid(),
            r.id,
            r.version,
            channel,
            r.status,
            r.message,
            now().isoformat(),
        )
    audit(run, r, "CUSTOMER_NOTIFICATION_CREATED")


def move(run, r, target, event, message="", user=None, error=None):
    previous = r.status
    if target not in TRANSITIONS.get(previous, set()):
        raise ValueError(f"Invalid transition {previous} to {target}")
    r.status = target
    if message:
        r.message = message
    save(run, r)
    run(
        "INSERT INTO approval_status_history VALUES (?,?,?,?,?,?,?)",
        uid(),
        r.id,
        r.version,
        previous,
        target,
        now().isoformat(),
        user.id if user else "workflow",
    )
    audit(run, r, event, user, previous, error)
    if message:
        notify(run, r)


def expire(run, r):
    if r.status in WAITING | {
        "EXECUTION_PENDING",
        "APPROVED",
    } and now() >= datetime.fromisoformat(r.expires_at):
        r.execution_status = "STOPPED"
        move(
            run,
            r,
            "EXPIRED",
            "APPROVAL_EXPIRED",
            "This request expired. Submit a new request for a fresh check.",
        )
        enqueue(run, r)
        return True
    return False


def allowed(user, r):
    if user.role == "CUSTOMER":
        return user.customer == r.customer_id
    if user.role == "SUPPORT_AGENT":
        return user.id == r.assigned and r.required_role == "SUPPORT_AGENT"
    return user.role in {"ADMIN", "SUPPORT_MANAGER"}


def queue(
    db,
    user,
    conversation=None,
    status=None,
    kind=None,
    priority=None,
    day=None,
    search="",
):
    authorize(user, "ADMIN", "CUSTOMER", "SUPPORT_MANAGER", "SUPPORT_AGENT")
    clauses = []
    args = []
    for key, value in (
        ("conversation_id", conversation),
        ("status", status),
        ("transaction_type", kind),
        ("priority", priority),
        ("customer", user.customer),
        ("assigned", user.id if user.role == "SUPPORT_AGENT" else None),
    ):
        if value:
            clauses.append(key + "=?")
            args.append(value)
    if day:
        clauses.append("substr(created_at,1,10)=?")
        args.append(str(day))
    if search:
        clauses.append("(order_id=? OR customer=? OR id LIKE ?)")
        args.extend([search.lstrip("#"), search, search + "%"])
    sql = (
        "SELECT body FROM approval_requests WHERE "
        + (" AND ".join(clauses) or "1=1")
        + " ORDER BY created_at DESC"
    )
    with db.transaction() as run:
        rows = [ApprovalRequest.model_validate_json(row[0]) for row in run(sql, *args)]
    return [r for r in rows if allowed(user, r)]


def history(db, user, rid):
    authorize(user, "ADMIN", "CUSTOMER", "SUPPORT_MANAGER", "SUPPORT_AGENT")
    with db.transaction() as run:
        if not allowed(user, read(run, rid)):
            raise PermissionError("Access denied")
        result = {
            "notifications": run(
                "SELECT at,message FROM notification_events WHERE request_id=? AND channel='IN_APP' ORDER BY at",
                rid,
            ).fetchall()
        }
        if user.role != "CUSTOMER":
            result["decisions"] = [
                json.loads(row[0])
                for row in run(
                    "SELECT body FROM approval_decisions WHERE request_id=? ORDER BY version",
                    rid,
                )
            ]
            result["confirmations"] = run(
                "SELECT version,customer,accepted,at FROM customer_confirmations WHERE request_id=?",
                rid,
            ).fetchall()
            result["transitions"] = run(
                "SELECT at,previous,status,actor FROM approval_status_history WHERE request_id=? ORDER BY at",
                rid,
            ).fetchall()
        return result


def events(db, user, search=""):
    authorize(user, "ADMIN")
    with db.transaction() as run:
        cur = run(
            """SELECT * FROM audit_events WHERE request_id LIKE ? OR correlation_id LIKE ? OR event LIKE ?
            OR order_id LIKE ? OR actor_id LIKE ? OR thread_id LIKE ? ORDER BY at DESC""",
            *([search + "%"] * 6),
        )
        keys = [col[0] for col in cur.description]
        return [dict(zip(keys, row, strict=True)) for row in cur]
