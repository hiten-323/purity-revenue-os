#!/usr/bin/env python3
"""16 Nov 2026 (Hiten 9:13/9:14 PM IST via CRO): atomic slot reservation for the box send gate.
  email_cap_reserve_box.py reserve <id> <bot> <lane> [ttl_seconds]   -> one JSON line {"ok":..,"why":..,...}
  email_cap_reserve_box.py release <id>                               -> RELEASED | COMMITTED | NONE
Caps (total 30; through 28 Nov 2026 Domestic 20 / Export 10; from 29 Nov Friday Export 30 /
Domestic 0, Mon-Thu and Sat Domestic 30 / Export 0; genuine replies skip the lane-day pause
but count in the combined 30) are checked and the reservation written under one
exclusive lock on the shared box ledger, so two senders can never both take the last slot.
Never sends anything."""
import json, os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
try:  # same EMAIL_DAILY_CAP the worker runs with (it can only LOWER the domestic lane)
    from dotenv import load_dotenv
    load_dotenv(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".env"), override=False)
except Exception:
    pass
from app.services import human_pace as hp
cmd = sys.argv[1] if len(sys.argv) > 1 else ""
if cmd == "reserve" and len(sys.argv) >= 5:
    rid, bot, lane = sys.argv[2:5]
    ttl = float(sys.argv[5]) if len(sys.argv) > 5 else hp.BOX_RESERVE_TTL_S
    ttl = max(60.0, min(ttl, float(hp.BOX_RESERVE_TTL_S)))
    kind = sys.argv[6] if len(sys.argv) > 6 else ""
    ok, why, info = hp.reserve_slot(rid, bot, lane, ttl=ttl, kind=kind)
    print(json.dumps({"ok": ok, "why": why, **info}))
    sys.exit(0 if ok else 1)
if cmd == "release" and len(sys.argv) >= 3:
    print(hp.release_slot(sys.argv[2])); sys.exit(0)
print("usage: reserve <id> <bot> <lane> [ttl] [kind] | release <id>"); sys.exit(2)
