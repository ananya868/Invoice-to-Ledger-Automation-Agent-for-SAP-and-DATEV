"""Read-only check of the audit hash chain. Exit code 1 if anything is wrong.

    python -m scripts.verify_audit_log
    python -m scripts.verify_audit_log --after-id N    # only entries after audit_id N

Detects edited entries, forks and entries removed from the middle. It cannot detect entries
removed from the end, or a fully recomputed chain: both need the last hash stored outside
this database. created_at is not part of the hash.
"""

import argparse
import sys
from collections import Counter

from sqlalchemy import select

from app.audit import compute_entry_hash
from app.db import SessionLocal
from app.models import AuditLog


def main() -> int:
    parser = argparse.ArgumentParser(description="Verify the audit log hash chain")
    parser.add_argument("--after-id", type=int, default=0)
    args = parser.parse_args()

    with SessionLocal() as db:
        expected_prev = None
        if args.after_id:
            expected_prev = db.scalar(select(AuditLog.hash).where(AuditLog.audit_id == args.after_id))
            if expected_prev is None:
                print(f"No audit entry with id {args.after_id}")
                return 1

        columns = (
            AuditLog.audit_id, AuditLog.entity_type, AuditLog.entity_id, AuditLog.action,
            AuditLog.payload, AuditLog.prev_hash, AuditLog.hash,
        )
        rows = db.execute(select(*columns).where(AuditLog.audit_id > args.after_id).order_by(AuditLog.audit_id)).all()

    edited, broken = [], []
    children: Counter = Counter()
    for row in rows:
        if compute_entry_hash(row.prev_hash, row.entity_type, row.entity_id, row.action, row.payload) != row.hash:
            edited.append(row.audit_id)
        if row.prev_hash != expected_prev:
            broken.append(row.audit_id)
        children[row.prev_hash] += 1
        expected_prev = row.hash

    print(f"Entries checked:       {len(rows)}")
    print(f"Edited (hash wrong):   {len(edited)} {edited[:5] if edited else ''}")
    print(f"Broken links:          {len(broken)}" + (f" (ids {broken[0]} to {broken[-1]})" if broken else ""))
    print(f"Forked parents:        {sum(1 for n in children.values() if n > 1)}")
    ok = not edited and not broken
    print("RESULT: " + ("intact" if ok else "NOT intact"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
