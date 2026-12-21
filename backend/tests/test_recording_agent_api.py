from datetime import date
from pathlib import Path

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from app.api import recording_agent_router as api


def _db():
    engine = create_engine("sqlite://")
    with engine.begin() as c:
        c.execute(text("""
            CREATE TABLE call_results (
                id INTEGER PRIMARY KEY, call_id TEXT, lead_id INTEGER,
                created_at TEXT, started_at TEXT, ended_at TEXT,
                duration_seconds REAL, connected INTEGER,
                reached_decision_maker INTEGER, outcome TEXT, summary TEXT,
                recording_path TEXT, city TEXT, business_type TEXT
            )
        """))
        c.execute(text("CREATE TABLE b2b_leads (id INTEGER PRIMARY KEY, company TEXT, city TEXT)"))
        c.execute(text("CREATE TABLE call_history (lead_id INTEGER, call_date TEXT, call_transcript TEXT)"))
        c.execute(text("""
            INSERT INTO b2b_leads(id, company, city) VALUES (7, 'Cafe Example', 'Abohar')
        """))
        c.execute(text("""
            INSERT INTO call_results(
                id, call_id, lead_id, created_at, started_at, ended_at,
                duration_seconds, connected, reached_decision_maker,
                outcome, summary, recording_path, city, business_type
            ) VALUES (
                1, 'ppp-7-test123', 7, '2026-12-12 10:00:00',
                '2026-12-12 10:00:00', '2026-12-12 10:01:00',
                60, 1, 1, 'INTERESTED', 'Asked for catalogue', '',
                'Abohar', 'Cafe'
            )
        """))
        c.execute(text("""
            INSERT INTO call_history(lead_id, call_date, call_transcript)
            VALUES (7, '2026-12-12 10:01:10', 'Buyer asked about price and margin.')
        """))
    return engine


def test_agent_search_finds_transcript_and_orders_metadata(tmp_path, monkeypatch):
    root = tmp_path / "recordings"
    audio = root / "2026-12-12" / "ppp-7-test123" / "audio.ogg"
    audio.parent.mkdir(parents=True)
    audio.write_bytes(b"x" * 6144)
    monkeypatch.setenv("CALL_RECORDINGS_DIR", str(root))
    engine = _db()
    with Session(engine) as db:
        result = api.search_recordings(
            q="price", from_date=None, to_date=None, outcome="", city="",
            connected=None, include_transcript=True, sort_by="duration_seconds",
            sort_order="desc", limit=10, offset=0, db=db,
        )
    assert result["total_matches"] == 1
    item = result["results"][0]
    assert item["lead_name"] == "Cafe Example"
    assert item["recording_available"] is True
    assert item["audio_url"].endswith("/ppp-7-test123/audio")
    assert "price and margin" in item["transcript"]
    assert "phone" not in item and "email" not in item
    engine.dispose()


def test_agent_audio_path_rejects_outside_root_and_bad_call_ref(tmp_path, monkeypatch):
    root = tmp_path / "recordings"
    outside = tmp_path / "outside" / "ppp-7-test123"
    outside.mkdir(parents=True)
    audio = outside / "audio.ogg"
    audio.write_bytes(b"x" * 6144)
    monkeypatch.setenv("CALL_RECORDINGS_DIR", str(root))
    row = {"call_id": "ppp-7-test123", "recording_path": str(audio),
           "started_at": None, "created_at": None}
    assert api._audio_path(row) is None
    engine = _db()
    with Session(engine) as db:
        with pytest.raises(HTTPException) as exc:
            api.get_recording_audio("../secrets", db)
    assert exc.value.status_code == 404
    engine.dispose()


def test_ist_date_boundaries_are_converted_to_utc():
    assert api._utc_boundary(date(2026, 12, 12)) == "2026-12-11 18:30:00"


def test_recording_agent_token_is_separate_from_admin_secret(monkeypatch):
    from starlette.requests import Request
    from app.api.auth import require_recording_agent_token

    def request(headers):
        return Request({
            "type": "http", "method": "GET", "path": "/api/v1/recordings/summary",
            "headers": [(k.lower().encode(), v.encode()) for k, v in headers.items()],
            "query_string": b"", "server": ("test", 80), "client": ("test", 1),
            "scheme": "http",
        })

    monkeypatch.delenv("RECORDING_AGENT_API_TOKEN", raising=False)
    monkeypatch.delenv("OUTREACH_STATUS_API_TOKEN", raising=False)
    monkeypatch.setenv("API_ADMIN_SECRET", "admin-only")
    with pytest.raises(HTTPException) as exc:
        require_recording_agent_token(request({"Authorization": "Bearer admin-only"}))
    assert exc.value.status_code == 503

    monkeypatch.setenv("RECORDING_AGENT_API_TOKEN", "agent-only")
    assert require_recording_agent_token(request({"Authorization": "Bearer agent-only"})) is None
    with pytest.raises(HTTPException) as exc:
        require_recording_agent_token(request({"Authorization": "Bearer wrong"}))
    assert exc.value.status_code == 403
