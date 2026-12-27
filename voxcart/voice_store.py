"""Shared channel metadata and single-use Realtime tickets."""

import hashlib
import json
import os
import secrets
from datetime import timedelta

from .approval import authorize, directory, now, uid
from .knowledge import ROOT


def setup_voice(db):
    with db.transaction(write=True) as run:
        for sql in (
            (ROOT / "migrations/004_voice.sql")
            .read_text(encoding="utf-8-sig")
            .split(";")
        ):
            if sql.strip():
                run(sql)
    cleanup(db)


def cleanup(db):
    stamp = now()
    cutoff = (
        stamp - timedelta(days=max(1, int(os.getenv("VOICE_RETENTION_DAYS", "30"))))
    ).isoformat()
    with db.transaction(write=True) as run:
        run(
            "UPDATE voice_sessions SET status='EXPIRED', ticket_digest=NULL, ended_at=? WHERE expires_at<=? AND ended_at IS NULL",
            stamp.isoformat(),
            stamp.isoformat(),
        )
        run("DELETE FROM voice_challenges WHERE expires_at<=?", stamp.isoformat())
        run(
            "UPDATE conversation_turns SET status='UNKNOWN' WHERE created_at<? AND status='RUNNING'",
            (stamp - timedelta(minutes=10)).isoformat(),
        )
        run("DELETE FROM voice_events WHERE created_at<?", cutoff)
        run("DELETE FROM conversation_turns WHERE created_at<?", cutoff)
        run(
            "DELETE FROM voice_sessions WHERE created_at<? AND NOT EXISTS(SELECT 1 FROM conversation_turns WHERE session_id=voice_sessions.id) AND NOT EXISTS(SELECT 1 FROM voice_events WHERE session_id=voice_sessions.id)",
            cutoff,
        )


def owner(db, user, tid):
    authorize(user, "CUSTOMER")
    if not db.threads(user.customer).get(tid, "").startswith("[P3] "):
        raise PermissionError("Conversation unavailable")


def event(db, tid, sid, name, **metrics):
    with db.transaction(write=True) as run:
        run(
            "INSERT INTO voice_events VALUES (?,?,?,?,?,?)",
            uid(),
            tid,
            sid,
            name,
            now().isoformat(),
            json.dumps(metrics),
        )


def throttle(db, user, tid, operation):
    owner(db, user, tid)
    with db.transaction(write=True) as run:
        if db.pg:
            run(
                "SELECT id FROM vc_threads WHERE customer=? ORDER BY id FOR UPDATE",
                user.customer,
            )
        count = run(
            """SELECT count(*) FROM voice_events e JOIN vc_threads t ON e.conversation_id=t.id
                  WHERE customer=? AND event=? AND created_at>=?""",
            user.customer,
            operation,
            (now() - timedelta(minutes=1)).isoformat(),
        ).fetchone()[0]
        if count >= int(os.getenv("VOICE_RATE_PER_MIN", "20")):
            raise ValueError("Too many voice requests. Please wait a minute.")
        run(
            "INSERT INTO voice_events VALUES (?,?,?,?,?,?)",
            uid(),
            tid,
            None,
            operation,
            now().isoformat(),
            "{}",
        )


def digest(token):
    return hashlib.sha256(token.encode()).hexdigest()


class VoiceSessionManager:
    def __init__(self, db):
        self.db = db

    def issue(self, user, tid, auth_expiry):
        owner(self.db, user, tid)
        token = secrets.token_urlsafe(32)
        stamp = now()
        expiry = min(auth_expiry, stamp + timedelta(seconds=90))
        with self.db.transaction(write=True) as run:
            run(
                """INSERT INTO voice_sessions(id,conversation_id,actor,customer,ticket_digest,expires_at,created_at,status)
                VALUES (?,?,?,?,?,?,?,'ISSUED')""",
                uid(),
                tid,
                user.id,
                user.customer,
                digest(token),
                expiry.isoformat(),
                stamp.isoformat(),
            )
            run(
                "UPDATE voice_sessions SET metrics=? WHERE ticket_digest=?",
                json.dumps({"auth_expiry": auth_expiry.isoformat()}),
                digest(token),
            )
        return token

    def redeem(self, token):
        from datetime import datetime

        stamp = now()
        with self.db.transaction(write=True) as run:
            row = run(
                """UPDATE voice_sessions SET ticket_digest=NULL,status='ACTIVE',started_at=?
                WHERE ticket_digest=? AND expires_at>? AND status='ISSUED'
                RETURNING id,conversation_id,actor,customer,metrics""",
                stamp.isoformat(),
                digest(token),
                stamp.isoformat(),
            ).fetchone()
            if not row:
                raise PermissionError("Invalid session")
            sid, tid, actor, cid, raw = row
            user = next(
                (
                    p
                    for p in directory().values()
                    if p.id == actor and p.customer == cid
                ),
                None,
            )
            if not user:
                raise PermissionError("Unknown account")
            authorize(user, "CUSTOMER")
            expiry = min(
                datetime.fromisoformat(json.loads(raw)["auth_expiry"]),
                stamp
                + timedelta(
                    seconds=min(1800, int(os.getenv("VOICE_SESSION_SECONDS", "300")))
                ),
            )
            run(
                "UPDATE voice_sessions SET expires_at=? WHERE id=?",
                expiry.isoformat(),
                sid,
            )
        try:
            throttle(self.db, user, tid, "CONNECT")
        except (ValueError, PermissionError):
            self.close(sid)
            raise
        return sid, tid, user, expiry

    def verify(self, sid, user, tid):
        owner(self.db, user, tid)
        with self.db.transaction() as run:
            if not run(
                """SELECT 1 FROM voice_sessions WHERE id=? AND actor=? AND customer=? AND conversation_id=?
                AND status='ACTIVE' AND expires_at>?""",
                sid,
                user.id,
                user.customer,
                tid,
                now().isoformat(),
            ).fetchone():
                raise PermissionError("Expired voice session")

    def close(self, sid):
        with self.db.transaction(write=True) as run:
            run(
                "UPDATE voice_sessions SET ended_at=?,status='CLOSED',ticket_digest=NULL WHERE id=? AND ended_at IS NULL",
                now().isoformat(),
                sid,
            )
