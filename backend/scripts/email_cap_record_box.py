#!/usr/bin/env python3
"""Append one box send to the shared cap ledger (no addresses stored: bot, IST time, hashed recipient).
Usage: email_cap_record_box.py <id> <YYYY-MM-DD HH:MM:SS IST> <bot> <sha1-of-recipient>. Idempotent per id.
16 Nov 2026: if <id> is a live reservation (email_cap_reserve_box.py), it becomes a counted send."""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from app.services import human_pace as hp
sid, ts, bot, rh = sys.argv[1:5]
print(hp.commit_box_send(sid, ts, bot, rh))
