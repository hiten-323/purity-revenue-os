"""Backfill transcript lessons into CallResult rows (idempotent).

Calls that ended before the listening layer existed still carry a transcript
in call_history. This mines each one and merges the signals into the matching
call_results row, so the very next dial benefits from calls already made.
"""
import sys
from datetime import timedelta

sys.path.insert(0, "/opt/purity-revenue-os/purity-revenue-os/backend")

from app.database.database import SessionLocal
from app.models.models import CallHistory
from app.services.call_intelligence.listening import mine
from app.services.call_intelligence.models import CallResult

MAX = int(sys.argv[1]) if len(sys.argv) > 1 else 500


def main() -> int:
    db = SessionLocal()
    done = 0
    try:
        rows = (db.query(CallHistory)
                  .filter(CallHistory.call_transcript.isnot(None))
                  .order_by(CallHistory.id.desc()).limit(MAX).all())
        for h in rows:
            t = (h.call_transcript or "").strip()
            if len(t) < 40:
                continue
            when = h.call_date
            q = db.query(CallResult).filter(CallResult.lead_id == h.lead_id)
            if when is not None:
                q = q.filter(CallResult.started_at >= when - timedelta(hours=6),
                             CallResult.started_at <= when + timedelta(hours=6))
            res = q.order_by(CallResult.id.desc()).first()
            if res is None:
                continue
            ev = dict(res.evidence or {})
            m = mine(t)
            if not m:
                continue
            lessons = dict(res.lessons or {})
            for kind in ("worked", "failed"):
                vals = list(lessons.get(kind) or [])
                for v in (m.get("lessons") or {}).get(kind) or []:
                    if v not in vals:
                        vals.append(v)
                lessons[kind] = vals[:8]
            res.lessons = lessons
            ev.update(m.get("evidence") or {})
            res.evidence = ev
            if not res.objections and m.get("objections"):
                res.objections = list(m["objections"])
            done += 1
            if done % 50 == 0:
                db.commit()
        db.commit()
        print(f"backfilled {done} call_results from {len(rows)} transcripts")
    finally:
        db.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())


