#!/usr/bin/env python3
"""Read-only: print today's shared email-cap counts as JSON (used by the box send gate).
4 Nov 2026 (Hiten 15:23 IST): one cap across server + box. 16 Nov 2026: total 30 with lanes
day-based lanes (through 28 Nov 2026 Domestic 20 / Export 10; from 29 Nov Friday Export 30 /
Domestic 0, Mon-Thu and Sat Domestic 30 / Export 0). Live reservations reported separately."""
import json, os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
try:  # same EMAIL_DAILY_CAP the worker runs with (it can only LOWER the domestic lane)
    from dotenv import load_dotenv
    load_dotenv(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".env"), override=False)
except Exception:
    pass
from app.services import human_pace as hp
res = hp.reserved_counts()
lanes = hp.box_lane_counts()
print(json.dumps({"day": hp._today(), "server": hp.server_daily_count(), "box": hp.box_sent_today(),
                  "cap": hp.EMAIL_DAILY_HARD_MAX, "server_env_cap": hp.effective_daily_cap(),
                  "domestic_cap": hp.domestic_cap(), "export_cap": hp.export_cap(),
                  "box_domestic": lanes["DOMESTIC"], "box_export": lanes["EXPORT"],
                  "reserved_domestic": res["DOMESTIC"], "reserved_export": res["EXPORT"],
                  "reserved_server": res["server"]}))
