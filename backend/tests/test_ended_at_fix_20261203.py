"""ended-at-fix (3 Dec 2026, Hiten pt395u). Offline: in-memory DB / fixture sqlite + fake probe. Zero dials/sends."""
from __future__ import annotations

import sqlite3
from datetime import date, datetime, timezone

from sqlalchemy.orm import sessionmaker

from app.models.models import B2BLead, Base
from conftest import memory_engine
from app.api.founder_router import (post_ai_call_outcome, AICallOutcomeBody,
                                    post_ai_call_timing, AICallTimingBody)
from app.services import learning_adaptation as LA
from app.services.outreach_intelligence import call_audit as CA

DAY = date(2026, 12, 3)


def _db():
    eng = memory_engine()
    Base.metadata.create_all(eng)
    return sessionmaker(bind=eng)()


def _hung_up_call(db):
    from app.services.call_intelligence.capture import find_result
    lead = B2BLead(company="T Cafe", phone="9876500011", segment="cafe")
    db.add(lead); db.commit()
    ref = "ppp-%d-late" % lead.id
    post_ai_call_outcome(AICallOutcomeBody(
        lead_id=lead.id, outcome="CALLEE_HUNGUP", summary="hung up", call_ref=ref,
        answered_at="2026-12-03T04:21:52Z", ended_at="2026-12-03T04:22:06Z"), db)
    return lead, ref, find_result(db, ref)


def _real_ogg(root, ref):
    """Real, ffprobe-decodable audio.ogg at <root>/<day>/<ref>/audio.ogg so the endpoint accepts the path."""
    import subprocess
    d = root / "2026-12-03" / ref
    d.mkdir(parents=True)
    f = d / "audio.ogg"
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i", "sine=f=440:d=3", "-c:a", "libopus", str(f)], check=True)
    assert f.stat().st_size >= 1024
    return str(f)


def test_late_recording_path_ping_does_not_extend_ended_at(tmp_path, monkeypatch):
    monkeypatch.delenv("AI_TIMING_FREEZE_ENDED_AT", raising=False)
    monkeypatch.setenv("CALL_RECORDINGS_DIR", str(tmp_path))
    db = _db()
    lead, ref, row = _hung_up_call(db)
    before_end, before_dur = row.ended_at, row.duration_seconds
    assert abs(before_dur - 14) < 1
    out = post_ai_call_timing(AICallTimingBody(lead_id=lead.id, call_ref=ref, answered_at="2026-12-03T04:21:52Z",
                                               ended_at="2026-12-03T04:22:27Z", recording_path=_real_ogg(tmp_path, ref)), db)
    db.refresh(row)
    assert out["ok"] and row.recording_path                      # the ping was accepted and the path saved ...
    assert row.ended_at == before_end                            # ... but ended_at was NOT extended
    assert abs(row.duration_seconds - before_dur) < 0.01 and row.duration_seconds < 20


def test_hangup_ping_without_recording_path_still_extends(monkeypatch):
    monkeypatch.delenv("AI_TIMING_FREEZE_ENDED_AT", raising=False)
    db = _db()
    lead, ref, row = _hung_up_call(db)
    out = post_ai_call_timing(AICallTimingBody(lead_id=lead.id, call_ref=ref, answered_at="2026-12-03T04:21:52Z",
                                               ended_at="2026-12-03T04:22:27Z"), db)
    assert abs(out["duration_seconds"] - 35) < 1


def test_path_ping_fills_missing_ended_at_and_kill_switch(tmp_path, monkeypatch):
    monkeypatch.delenv("AI_TIMING_FREEZE_ENDED_AT", raising=False)
    monkeypatch.setenv("CALL_RECORDINGS_DIR", str(tmp_path))
    db = _db()
    lead, ref, row = _hung_up_call(db)
    row.ended_at = None; row.duration_seconds = None; db.commit()
    path = _real_ogg(tmp_path, ref)
    post_ai_call_timing(AICallTimingBody(lead_id=lead.id, call_ref=ref, answered_at="2026-12-03T04:21:52Z",
                                         ended_at="2026-12-03T04:22:06Z", recording_path=path), db)
    db.refresh(row)
    assert row.ended_at is not None                       # missing value is still filled
    first = row.ended_at
    post_ai_call_timing(AICallTimingBody(lead_id=lead.id, call_ref=ref, ended_at="2026-12-03T04:22:27Z", recording_path=path), db)
    db.refresh(row)
    assert row.ended_at == first                          # guard on
    monkeypatch.setenv("AI_TIMING_FREEZE_ENDED_AT", "0")  # kill switch restores old behaviour
    post_ai_call_timing(AICallTimingBody(lead_id=lead.id, call_ref=ref, ended_at="2026-12-03T04:22:27Z", recording_path=path), db)
    db.refresh(row)
    assert row.ended_at > first


def _utc(h, m, s=0):
    return datetime(2026, 12, 3, h, m, s, tzinfo=LA.IST).astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S.%f")


def _audit_db(with_history=True, hist=None):
    c = sqlite3.connect(":memory:")
    c.executescript("""
    CREATE TABLE b2b_leads (id INTEGER PRIMARY KEY, company TEXT);
    CREATE TABLE call_results (id INTEGER PRIMARY KEY, call_id TEXT, lead_id INTEGER, connected INTEGER,
      duration_seconds REAL, recording_path TEXT, started_at TEXT, ended_at TEXT, created_at TEXT, status TEXT);
    CREATE TABLE call_history (id INTEGER PRIMARY KEY, lead_id INTEGER, call_date TEXT, duration REAL);
    """)
    # (ref, inflated duration_seconds, history duration, ogg seconds) from the 3 Dec flagged calls
    for i, (ref, inflated, hd, _ogg) in enumerate([("ppp-2595-a", 34.519, 13.05, 12.4), ("ppp-2669-a", 38.316, 13.771, 12.5),
                                                  ("ppp-3065-a", 27.539, 5.036, 4.7)], 1):
        c.execute("INSERT INTO b2b_leads VALUES (?,?)", (i, f"Lead {i}"))
        c.execute("INSERT INTO call_results (call_id,lead_id,connected,duration_seconds,started_at,ended_at,created_at,status) VALUES (?,?,?,?,?,?,?,?)",
                  (ref, i, 1, inflated, _utc(10, i, 0), _utc(10, i, 40), _utc(10, i, 0), "FINAL"))
        if with_history:
            c.execute("INSERT INTO call_history (lead_id, call_date, duration) VALUES (?,?,?)", (i, _utc(10, i, 20), hd))
    return c


def _mk(root, ref):
    d = root / "2026-12-03" / ref
    d.mkdir(parents=True)
    (d / "audio.ogg").write_bytes(b"x" * 60000)


def _probe_by_ref(durs):
    return lambda p: {"ok": True, "duration": durs[p.split("/")[-2]], "channels": 2, "rms": [-30.0, -20.0], "error": None}


def test_audit_uses_call_history_duration_no_false_flags(tmp_path):
    durs = {"ppp-2595-a": 12.4, "ppp-2669-a": 12.5, "ppp-3065-a": 4.7}
    for r in durs:
        _mk(tmp_path, r)
    ra = CA.build_recording_audit(_audit_db(), DAY, str(tmp_path), probe=_probe_by_ref(durs))
    assert not [f for f in ra["flagged_calls"] if f["issue"].startswith("audio_vs_call_duration_mismatch")]
    assert ra["issues_count"] == 0


def test_audit_falls_back_to_call_results_when_no_history(tmp_path):
    durs = {"ppp-2595-a": 12.4, "ppp-2669-a": 12.5, "ppp-3065-a": 4.7}
    for r in durs:
        _mk(tmp_path, r)
    ra = CA.build_recording_audit(_audit_db(with_history=False), DAY, str(tmp_path), probe=_probe_by_ref(durs))
    got = {f["call_ref"] for f in ra["flagged_calls"] if f["issue"].startswith("audio_vs_call_duration_mismatch")}
    assert got == {"ppp-2595-a", "ppp-2669-a", "ppp-3065-a"}   # old behaviour (inflated cr only) -> the 3 false flags


def test_audit_still_flags_real_truncation(tmp_path):
    durs = {"ppp-2595-a": 3.0, "ppp-2669-a": 12.5, "ppp-3065-a": 4.7}   # lead 1: 60s call but only 3s of audio
    c = _audit_db()
    c.execute("UPDATE call_history SET duration=60 WHERE lead_id=1"); c.execute("UPDATE call_results SET duration_seconds=61 WHERE lead_id=1")
    for r in durs:
        _mk(tmp_path, r)
    ra = CA.build_recording_audit(c, DAY, str(tmp_path), probe=_probe_by_ref(durs))
    assert {f["call_ref"] for f in ra["flagged_calls"] if f["issue"].startswith("audio_vs_call_duration_mismatch")} == {"ppp-2595-a"}
