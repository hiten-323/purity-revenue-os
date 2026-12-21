"""Poll Zoho inbox via internal API every 15 min (cron). Secret stays in .env."""
import os, sys
import httpx
from dotenv import load_dotenv
load_dotenv(".env")
secret = (os.getenv("API_ADMIN_SECRET") or "").strip()
days = sys.argv[1] if len(sys.argv) > 1 else "7"
r = httpx.post(f"http://127.0.0.1:8003/api/v1/email/sync-replies?days={days}",
               headers={"x-api-admin-secret": secret}, timeout=180)
print(r.status_code, r.text[:500])
