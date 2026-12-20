import importlib.util
import json
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "whatsapp_unblock_stale.py"
spec = importlib.util.spec_from_file_location("whatsapp_unblock_stale", SCRIPT)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


def _db(path):
    conn = sqlite3.connect(path)
    conn.executescript("""
    CREATE TABLE b2b_leads (
      id INTEGER PRIMARY KEY, phone TEXT, whatsapp_number TEXT, consent_phone TEXT,
      status TEXT, contact_status TEXT, do_not_call INTEGER
    );
    CREATE TABLE outbound_whatsapp (
      lead_id INTEGER, recipient TEXT, status TEXT, whatsapp_response TEXT,
      created_at TEXT, failed_at TEXT
    );
    CREATE TABLE workflow_events (
      lead_id INTEGER, event_type TEXT, payload TEXT, occurred_at TEXT
    );
    """)
    conn.commit()
    return conn


def _add_lead(conn, lead_id, phone):
    conn.execute(
        "INSERT INTO b2b_leads VALUES (?, ?, ?, ?, 'WHATSAPP_FAILED', 'CONTACTABLE', 0)",
        (lead_id, phone, phone, phone),
    )


def _add_failure(conn, lead_id, phone, code, at):
    conn.execute(
        "INSERT INTO outbound_whatsapp VALUES (?, ?, 'FAILED', ?, ?, ?)",
        (lead_id, phone, json.dumps({"vendor_error_code": code}), at.isoformat(), at.isoformat()),
    )


def test_131026_is_not_released_by_72_hour_unblock(tmp_path):
    path = tmp_path / "wa.db"
    conn = _db(path)
    now = datetime.utcnow()
    _add_lead(conn, 1, "+919876543210")
    _add_failure(conn, 1, "+919876543210", "131026", now - timedelta(days=40))
    conn.commit()
    conn.close()

    result = module.unblock_stale(str(path), now=now)
    conn = sqlite3.connect(path)
    status = conn.execute("SELECT status FROM b2b_leads WHERE id=1").fetchone()[0]
    conn.close()
    assert result["unblocked"] == 0
    assert status == "WHATSAPP_FAILED"


def test_131026_releases_only_after_same_number_founder_evidence(tmp_path):
    path = tmp_path / "wa.db"
    conn = _db(path)
    now = datetime.utcnow()
    _add_lead(conn, 1, "+919876543210")
    _add_failure(conn, 1, "+919876543210", "131026", now - timedelta(days=40))
    conn.execute(
        "INSERT INTO workflow_events VALUES (?, ?, ?, ?)",
        (1, "WHATSAPP_NUMBER_REVERIFIED", json.dumps({
            "consent_phone": "+919876543210", "whatsapp_active": True,
            "verified_by": "founder", "evidence_sha256": "a" * 64,
        }), now.isoformat()),
    )
    conn.commit()
    conn.close()

    result = module.unblock_stale(str(path), now=now)
    conn = sqlite3.connect(path)
    status = conn.execute("SELECT status FROM b2b_leads WHERE id=1").fetchone()[0]
    conn.close()
    assert result["unblocked"] == 1
    assert status == "WHATSAPP_OPTED_IN"


def test_131049_waits_16_days_not_72_hours(tmp_path):
    path = tmp_path / "wa.db"
    conn = _db(path)
    now = datetime.utcnow()
    _add_lead(conn, 1, "+919876543210")
    _add_failure(conn, 1, "+919876543210", "131049", now - timedelta(days=10))
    _add_lead(conn, 2, "+919876543211")
    _add_failure(conn, 2, "+919876543211", "131049", now - timedelta(days=17))
    conn.commit()
    conn.close()

    result = module.unblock_stale(str(path), now=now)
    conn = sqlite3.connect(path)
    statuses = dict(conn.execute("SELECT id,status FROM b2b_leads").fetchall())
    conn.close()
    assert result["unblocked"] == 1
    assert statuses[1] == "WHATSAPP_FAILED"
    assert statuses[2] == "WHATSAPP_OPTED_IN"


def test_131026_blocks_other_leads_sharing_same_destination(tmp_path):
    path = tmp_path / "wa.db"
    conn = _db(path)
    now = datetime.utcnow()
    _add_lead(conn, 1, "+919876543210")
    _add_lead(conn, 2, "+919876543210")
    _add_failure(conn, 1, "+919876543210", "131026", now - timedelta(days=40))
    conn.commit()
    conn.close()

    result = module.unblock_stale(str(path), now=now)
    conn = sqlite3.connect(path)
    statuses = dict(conn.execute("SELECT id,status FROM b2b_leads").fetchall())
    conn.close()
    assert result["unblocked"] == 0
    assert statuses[1] == "WHATSAPP_FAILED"
    assert statuses[2] == "WHATSAPP_FAILED"
