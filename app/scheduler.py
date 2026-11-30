"""Follow-up scheduler for Wholesale AI Partners.

Pure, testable job logic. It does NOT send messages and it NEVER starts
a new follow-up cycle. It only moves follow-ups through their lifecycle
based on real timestamps:

  draft / approved / scheduled  -> due       when due_at has passed
  due (or draft/approved/scheduled) -> overdue when due_at is more than
                                       24h in the past
  sent / failed / cancelled are never touched

A new cycle is started only by an explicit user action
(POST /api/followups/{lead_id}/next-cycle), which requires the previous
cycle to be finished. So a cycle can never restart unexpectedly.

Sending is a separate, human-approved action (POST /api/followups/send),
which requires the follow-up to be approved and a connected channel.
A scheduled job that is retried never creates a duplicate, because
(dedupe_key) is unique per lead + day + cycle.

Run tick() from a background thread (see app/main.py) or manually via
POST /api/followups/run-scheduler. It never depends on a browser being open.
"""
from __future__ import annotations

from datetime import datetime, timedelta

# Statuses the scheduler may advance. sent / failed / cancelled are final
# and are never touched; opted-out leads are skipped entirely.
ADVANCEABLE = ("draft", "approved", "scheduled", "due")


def _parse(value):
    if not value:
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


def tick(conn, now: datetime | None = None) -> dict:
    """Advance due/overdue follow-ups. Returns counts of what changed."""
    now = now or datetime.now()
    cur = conn.cursor()
    due = overdue = skipped_optout = 0
    rows = cur.execute(
        "SELECT f.id, f.due_at, f.status, l.opt_out FROM followups f "
        "JOIN leads l ON l.id = f.lead_id "
        "WHERE f.status IN ('draft', 'approved', 'scheduled', 'due')"
    ).fetchall()
    for row in rows:
        fid, due_at, status, opt_out = row["id"], row["due_at"], row["status"], row["opt_out"]
        if opt_out:
            skipped_optout += 1
            continue
        due_dt = _parse(due_at)
        if due_dt is None:
            continue
        if due_dt + timedelta(hours=24) <= now:
            cur.execute("UPDATE followups SET status='overdue' WHERE id=?", (fid,))
            overdue += 1
        elif due_dt <= now:
            cur.execute("UPDATE followups SET status='due' WHERE id=?", (fid,))
            due += 1
    conn.commit()
    return {"due_now": due, "overdue_now": overdue, "skipped_optout": skipped_optout}
