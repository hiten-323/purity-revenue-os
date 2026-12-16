#!/usr/bin/env python3
"""Daily Sales Learning Loop CLI (1 Dec 2026, Hiten t368u; 2 Dec 2026 t382u: + end-of-day
call audit -> next-day cold-call adaptation, see outreach_intelligence/call_audit.py).

Reads the real day's activity (IST) + a rolling 14-day window from the live DB
(read-only) and the box activity export, and writes the guarded next-day
adaptation to data/learning/. Never sends, dials, approves or edits any gate.

  .venv/bin/python scripts/run_daily_learning_loop.py \
      [--date YYYY-MM-DD] [--box-activity PATH] [--window-days 14] [--dry-run]
  .venv/bin/python scripts/run_daily_learning_loop.py --rollback   # previous day's adaptation
  .venv/bin/python scripts/run_daily_learning_loop.py --reset      # neutral (pre-loop ordering)

Exit 0 = written (or dry-run printed); 2 = refused by the guard; 1 = error (old file left in place).
"""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))

from app.services import learning_adaptation as LA  # noqa: E402
from app.services.outreach_intelligence import daily_learning as DL  # noqa: E402

DEFAULT_DB = BACKEND / "purity_beans.db"
DEFAULT_OUT = BACKEND / "data" / "learning"


def _db_path(arg: str | None) -> Path:
    if arg:
        return Path(arg)
    url = (os.getenv("DATABASE_URL") or "").strip()
    if url.startswith("sqlite:///") and url[10:]:
        return Path(url[10:])
    return DEFAULT_DB


def _gate_snapshot() -> dict:
    """Read-only snapshot of the live hard gates, for the report. Never writes."""
    snap = {}
    try:
        from app.services import hiten_approve_queue as q
        snap["SERVER_APPROVE_QUEUE_enabled"] = bool(q.enabled())
    except Exception as e:  # noqa: BLE001
        snap["SERVER_APPROVE_QUEUE_enabled"] = f"unreadable ({e.__class__.__name__})"
    try:
        from app.services import human_pace as hp
        snap["EMAIL_DAILY_HARD_MAX"] = getattr(hp, "EMAIL_DAILY_HARD_MAX", None)
        snap["domestic_cap"] = hp.domestic_cap()
    except Exception as e:  # noqa: BLE001
        snap["email_caps"] = f"unreadable ({e.__class__.__name__})"
    return snap


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", help="IST day to learn from (default: today IST)")
    ap.add_argument("--box-activity", help="JSON from /workspace/crm/learning_loop_box_export.py")
    ap.add_argument("--window-days", type=int, default=DL.WINDOW_DAYS)
    ap.add_argument("--db")
    ap.add_argument("--out-dir", default=str(DEFAULT_OUT))
    ap.add_argument("--dry-run", action="store_true", help="compute and print the summary; write nothing")
    ap.add_argument("--rollback", action="store_true", help="restore previous_adaptation.json")
    ap.add_argument("--reset", action="store_true", help="remove the adaptation (neutral ordering)")
    ap.add_argument("--json", action="store_true", help="print the full JSON instead of markdown")
    a = ap.parse_args(argv)
    out = Path(a.out_dir)
    if a.rollback:
        print(DL.rollback(out)); return 0
    if a.reset:
        print(DL.reset(out)); return 0
    day = datetime.strptime(a.date, "%Y-%m-%d").date() if a.date else datetime.now(LA.IST).date()
    box = None
    if a.box_activity:
        try:
            box = json.loads(Path(a.box_activity).read_text(encoding="utf-8"))
        except Exception as e:  # noqa: BLE001
            print(f"WARN box activity unreadable ({e.__class__.__name__}) - continuing without it", file=sys.stderr)
    db = _db_path(a.db)
    conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=30)
    try:
        ad = DL.build_adaptation(conn, day, box=box, window_days=a.window_days)
    except DL.AdaptationRejected as e:
        print(f"REFUSED by guard: {e}", file=sys.stderr); return 2
    finally:
        conn.close()
    ad["hard_gates"]["live_snapshot_read_only"] = _gate_snapshot()
    DL.validate(ad)
    # 2 Dec 2026 (Hiten t382u): end-of-day call audit summary (computed inside build_adaptation).
    ca, cca = ad.get("call_audit") or {}, ad.get("cold_call_adaptation") or {}
    if ca:
        t = ca.get("today", {})
        print(f"CALL AUDIT {ca.get('date')}: placed {t.get('placed', 0)}, answered {t.get('connected', 0)}, "
              f"early hang-ups {t.get('early_hangups_lt35s', 0)}, positive {t.get('positive', 0)}; "
              f"next-day hints {len(cca.get('next_day_call_hints') or [])}, dropped by gate {len(cca.get('dropped_hints') or [])}",
              file=sys.stderr)
    else:
        print("CALL AUDIT unavailable - cold-call brief stays unchanged tomorrow", file=sys.stderr)
    if a.dry_run:
        print(json.dumps(ad, indent=2, default=str) if a.json else DL.render_markdown(ad))
        print("DRY RUN - nothing written", file=sys.stderr)
        return 0
    paths = DL.write_outputs(ad, out)
    print(json.dumps(ad, indent=2, default=str) if a.json else DL.render_markdown(ad))
    print("WROTE " + json.dumps(paths), file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
