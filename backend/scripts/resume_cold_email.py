"""09:05 IST: release the cold first-touch drafts parked overnight.

Run by cron Mon-Sat. Flipping PARKED_COLD -> DRAFT lets auto_send approve them
inside its normal caps, wording and trust gates. Never approves by itself.
"""
import sqlite3

DB = "/opt/purity-revenue-os/purity-revenue-os/backend/purity_beans.db"
db = sqlite3.connect(DB)
cur = db.execute(
    "UPDATE email_drafts SET status='DRAFT' WHERE status='PARKED_COLD'")
db.commit()
print("cold drafts released:", cur.rowcount)
db.close()
