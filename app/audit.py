"""Hash-chained audit log.

Appending is read-last-hash then insert, so it must run one transaction at a time,
otherwise two writers share a parent and the chain forks. The lock has to last until
commit, and a pipeline transaction spans LLM calls that take seconds, so locking when
an entry is written would serialize every invoice. Instead, entries wait on the session
and are chained just before commit, where the lock is held for milliseconds.
"""

import datetime
import hashlib
import json

from sqlalchemy import event, select, text
from sqlalchemy.orm import Session, SessionTransaction

from app.models import AuditLog

_PENDING = "pending_audit_entries"
# The two-integer form of advisory locks cannot collide with the one-integer
# keys used by the duplicate check in app/rules/duplicates.py.
_CHAIN_LOCK = (4711, 1)


def compute_entry_hash(prev_hash: str | None, entity_type: str, entity_id: str, action: str, payload_json: str) -> str:
    digest_input = f"{prev_hash}|{entity_type}|{entity_id}|{action}|{payload_json}".encode("utf-8")
    return hashlib.sha256(digest_input).hexdigest()


def write_audit_entry(db: Session, entity_type: str, entity_id: str, action: str, payload: dict) -> None:
    """Record an event. It joins the chain when db commits, and is dropped on rollback."""
    if not db.in_transaction():
        db.begin()  # so that closing or rolling back the session discards the entry
    db.info.setdefault(_PENDING, []).append(
        {
            "entity_type": entity_type,
            "entity_id": entity_id,
            "action": action,
            "payload": json.dumps(payload, sort_keys=True, default=str),
            "created_at": datetime.datetime.utcnow(),
        }
    )


@event.listens_for(Session, "before_commit")
def _append_to_chain(db: Session) -> None:
    pending = db.info.get(_PENDING)
    if not pending:
        return

    # Take all business row locks first, so nothing waits on them while holding the chain lock.
    db.flush()
    db.execute(text("SELECT pg_advisory_xact_lock(:space, :key)"), {"space": _CHAIN_LOCK[0], "key": _CHAIN_LOCK[1]})

    prev_hash = db.execute(select(AuditLog.hash).order_by(AuditLog.audit_id.desc()).limit(1)).scalar_one_or_none()
    for fields in pending:
        entry_hash = compute_entry_hash(
            prev_hash, fields["entity_type"], fields["entity_id"], fields["action"], fields["payload"]
        )
        db.add(AuditLog(**fields, prev_hash=prev_hash, hash=entry_hash))
        prev_hash = entry_hash
    db.flush()


@event.listens_for(Session, "after_transaction_end")
def _clear_pending(db: Session, transaction: SessionTransaction) -> None:
    if transaction.parent is None:  # the outer transaction, whether committed, rolled back or closed
        db.info.pop(_PENDING, None)
