"""Call Recordings Audit (3 Dec 2026, Hiten t392u). Offline: fixture sqlite + fake ogg files + fake probe. Zero dials/sends."""
from __future__ import annotations

import sqlite3
from datetime import date, datetime, timezone

from app.services import learning_adaptation as LA
from app.services.outreach_intelligence import call_audit as CA

DAY = date(2026, 12, 3)


def _utc(h, m=0):
    return datetime(2026, 12, 3, h, m, tzinfo=LA.IST).astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S.%f")


def _db(rows):
    c = sqlite3.connect(":memory:")
    c.executescript("""
    CREATE TABLE b2b_leads (id INTEGER PRIMARY KEY, company TEXT);
    CREATE TABLE call_results (id INTEGER PRIMARY KEY, call_id TEXT, lead_id INTEGER, connected INTEGER,
      duration_seconds REAL, recording_path TEXT, started_at TEXT, created_at TEXT, status TEXT);
    """)
    for i, (ref, conn_, dur) in enumerate(rows, 1):
        c.execute("INSERT INTO b2b_leads VALUES (?,?)", (i, f"Lead {i}"))
        c.execute("INSERT INTO call_results (call_id,lead_id,connected,duration_seconds,started_at,created_at,status) VALUES (?,?,?,?,?,?,?)",
                  (ref, i, conn_, dur, _utc(10, i), _utc(10, i), "FINAL"))
    return c


def _rec(root, ref, nbytes):
    d = root / "2026-12-03" / ref
    d.mkdir(parents=True)
    (d / "audio.ogg").write_bytes(b"x" * nbytes)


def _probe(ok=True, dur=30.0, ch=2, rms=(-30.0, -20.0)):
    return lambda path: {"ok": ok, "duration": dur, "channels": ch, "rms": list(rms), "error": None if ok else "ffprobe_error"}


def _issues(ra):
    return {(f["call_ref"], f["issue"].split(" ")[0]) for f in ra["flagged_calls"]}


def test_valid_recording_clean(tmp_path, monkeypatch):
    monkeypatch.delenv("AI_CALL_AUDIT_RECORDINGS", raising=False)
    _rec(tmp_path, "ppp-1-a", 60000)
    ra = CA.build_recording_audit(_db([("ppp-1-a", 1, 30.0)]), DAY, str(tmp_path), probe=_probe())
    assert ra["answered_calls"] == 1 and ra["recordings_found"] == 1 and ra["coverage_pct"] == 100.0
    assert ra["issues_count"] == 0 and ra["total_mb"] > 0


def test_missing_recording_on_answered_call(tmp_path):
    ra = CA.build_recording_audit(_db([("ppp-2-a", 1, 20.0), ("ppp-3-a", 0, None)]), DAY, str(tmp_path), probe=_probe())
    assert _issues(ra) == {("ppp-2-a", "missing_recording_on_answered_call")}
    assert ra["coverage_pct"] == 0.0


def test_tiny_and_corrupt(tmp_path):
    _rec(tmp_path, "ppp-4-a", 100)
    _rec(tmp_path, "ppp-5-a", 60000)
    c = _db([("ppp-4-a", 1, 10.0), ("ppp-5-a", 1, 10.0)])
    ra = CA.build_recording_audit(c, DAY, str(tmp_path), probe=_probe(ok=False))
    assert _issues(ra) == {("ppp-4-a", "tiny_recording_lt5kb"), ("ppp-5-a", "unreadable_or_corrupt_ogg")}


def test_silent_channels_and_dead_air(tmp_path):
    for r in ("ppp-6-a", "ppp-7-a", "ppp-8-a"):
        _rec(tmp_path, r, 60000)
    c = _db([("ppp-6-a", 1, 30.0), ("ppp-7-a", 1, 30.0), ("ppp-8-a", 1, 30.0)])
    probes = {"ppp-6-a": (-120.0, -20.0), "ppp-7-a": (-30.0, -120.0), "ppp-8-a": (-90.0, -90.0)}
    ra = CA.build_recording_audit(c, DAY, str(tmp_path), probe=lambda p: _probe(rms=probes[p.split("/")[-2]])(p))
    assert _issues(ra) == {("ppp-6-a", "lead_channel_silent"), ("ppp-7-a", "agent_channel_silent"),
                           ("ppp-8-a", "dead_air_all_channels_silent")}


def test_duration_mismatch_and_orphan(tmp_path):
    _rec(tmp_path, "ppp-9-a", 60000)
    _rec(tmp_path, "ppp-orphan", 60000)
    ra = CA.build_recording_audit(_db([("ppp-9-a", 1, 100.0)]), DAY, str(tmp_path), probe=_probe(dur=20.0))
    assert _issues(ra) == {("ppp-9-a", "audio_vs_call_duration_mismatch"), ("ppp-orphan", "orphan_recording_no_call_row")}
    assert ra["orphans"] == 1


def test_kill_switch(tmp_path, monkeypatch):
    monkeypatch.setenv("AI_CALL_AUDIT_RECORDINGS", "0")
    ra = CA.build_recording_audit(_db([("ppp-1-a", 1, 30.0)]), DAY, str(tmp_path), probe=_probe())
    assert ra["enabled"] is False and "flagged_calls" not in ra
    assert CA.render_recording_markdown(ra)[-1].startswith("- Disabled")


def test_markdown_section(tmp_path):
    ra = CA.build_recording_audit(_db([("ppp-2-a", 1, 20.0)]), DAY, str(tmp_path), probe=_probe())
    md = "\n".join(CA.render_recording_markdown(ra))
    assert "### Call Recordings Audit" in md and "missing_recording_on_answered_call" in md


def test_real_ffprobe_on_generated_ogg(tmp_path):
    import shutil
    import subprocess
    if not (shutil.which("ffmpeg") and shutil.which("ffprobe")):
        return
    d = tmp_path / "2026-12-03" / "ppp-10-a"
    d.mkdir(parents=True)
    f = d / "audio.ogg"
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i", "sine=f=440:d=4", "-f", "lavfi", "-i", "anullsrc=r=48000:cl=mono:d=4",
                    "-filter_complex", "[0][1]amerge=inputs=2", "-c:a", "libopus", str(f)], check=True)
    ra = CA.build_recording_audit(_db([("ppp-10-a", 1, 4.0)]), DAY, str(tmp_path))
    assert ra["recordings_found"] == 1
    assert {x["issue"] for x in ra["flagged_calls"]} <= {"lead_channel_silent", "agent_channel_silent"}
    assert any(x["issue"] in ("lead_channel_silent", "agent_channel_silent") for x in ra["flagged_calls"])
