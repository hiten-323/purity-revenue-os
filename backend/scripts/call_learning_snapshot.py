"""Hourly call-learning snapshot: prove the loop compounds.

Writes one CALL_POLICY_SNAPSHOT row with the per-segment opener performance,
connect/interest rates and top objections, and prints the delta against the
previous snapshot. Read-only on call data; idempotent per hour.
"""
import json
import sys
from datetime import datetime

sys.path.insert(0, "/opt/purity-revenue-os/purity-revenue-os/backend")

from app.database.database import SessionLocal
from app.models.models import AgentLog
from app.services.call_intelligence import lessons as L, variants as V


def main() -> int:
    db = SessionLocal()
    try:
        rows = L.learnable_rows(db)
        agg = L.aggregate(db)
        segs = {}
        for bt in sorted({r.business_type for r in rows if r.business_type}):
            segs[bt] = V.variant_stats(rows, bt)
        summary = L.summarize(rows)
        payload = {
            "kind": "CALL_POLICY_SNAPSHOT",
            "version": 1,
            "at": datetime.utcnow().isoformat(),
            "sample": len(rows),
            "connect_rate": summary.get("connect_rate"),
            "interest_rate": summary.get("interest_rate"),
            "top_objections": summary.get("top_objections"),
            "openers": V.variant_stats(rows, None),
            "segments": segs,
        }
        prev = (db.query(AgentLog)
                  .filter(AgentLog.action == "CALL_POLICY_SNAPSHOT")
                  .order_by(AgentLog.id.desc()).first())
        if prev and isinstance(prev.payload, dict):
            for k in ("connect_rate", "interest_rate"):
                old = (prev.payload.get(k) or {}).get("rate")
                new = (summary.get(k) or {}).get("rate")
                if old is not None and new is not None:
                    payload[f"delta_{k}"] = round(new - old, 4)
        db.add(AgentLog(agent_name="ai_call_learning",
                        action="CALL_POLICY_SNAPSHOT",
                        timestamp=datetime.utcnow(), payload=payload))
        db.commit()
        print(json.dumps(payload, default=str)[:2000])
    finally:
        db.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
