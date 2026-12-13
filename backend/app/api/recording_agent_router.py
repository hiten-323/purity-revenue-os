"""Authenticated, read-only recording catalogue for Gemini and other agents.

Audio remains on the private VPS. This API exposes searchable call metadata,
optional transcript excerpts, and authenticated audio streaming; it never
returns filesystem paths or contact phone/email fields.
"""
from __future__ import annotations

import os
import re
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import FileResponse
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.api.auth import require_recording_agent_token
from app.database.database import get_db

router = APIRouter(prefix="/recordings", tags=["recording-agent"],
                   dependencies=[Depends(require_recording_agent_token)])
IST = ZoneInfo("Asia/Kolkata")
UTC = timezone.utc
DEFAULT_ROOT = "/opt/purity-revenue-os/recordings"
CALL_REF_RE = re.compile(r"^[A-Za-z0-9_-]{1,96}$")
SORT_COLUMNS = {
    "started_at": "COALESCE(cr.started_at, cr.created_at)",
    "duration_seconds": "COALESCE(cr.duration_seconds, 0)",
    "outcome": "COALESCE(cr.outcome, '')",
    "city": "COALESCE(l.city, cr.city, '')",
}


def _recordings_root() -> Path:
    return Path(os.getenv("CALL_RECORDINGS_DIR", DEFAULT_ROOT)).resolve()


def _utc_boundary(day: date) -> str:
    local = datetime.combine(day, time.min, tzinfo=IST)
    return local.astimezone(UTC).replace(tzinfo=None).strftime("%Y-%m-%d %H:%M:%S")


def _audio_path(row) -> Path | None:
    """Resolve a call's audio only inside the configured recordings root."""
    call_ref = str(row["call_id"] or "")
    if not CALL_REF_RE.fullmatch(call_ref):
        return None
    root = _recordings_root()
    candidates: list[Path] = []
    raw = row.get("recording_path") if hasattr(row, "get") else None
    if raw:
        candidates.append(Path(str(raw)))
    stamp = row.get("started_at") or row.get("created_at")
    if stamp:
        try:
            dt = datetime.fromisoformat(str(stamp).replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=UTC)
            day = dt.astimezone(IST).date().isoformat()
            candidates.append(root / day / call_ref / "audio.ogg")
        except (ValueError, TypeError):
            pass
    for candidate in candidates:
        try:
            resolved = candidate.resolve(strict=True)
            if root in resolved.parents and resolved.name == "audio.ogg" and resolved.parent.name == call_ref:
                if resolved.is_file() and resolved.stat().st_size >= 5 * 1024:
                    return resolved
        except (OSError, RuntimeError):
            continue
    try:
        for candidate in root.rglob("audio.ogg"):
            resolved = candidate.resolve(strict=True)
            if root in resolved.parents and resolved.parent.name == call_ref:
                if resolved.is_file() and resolved.stat().st_size >= 5 * 1024:
                    return resolved
    except (OSError, RuntimeError):
        pass
    return None


def _transcript_for_call(db: Session, row) -> str | None:
    started = row.get("started_at") or row.get("created_at")
    if not started:
        return None
    ended = row.get("ended_at") or started
    result = db.execute(text("""
        SELECT ch.call_transcript FROM call_history ch
        WHERE ch.lead_id = :lead_id AND ch.call_transcript IS NOT NULL
          AND trim(ch.call_transcript) != ''
          AND datetime(ch.call_date) >= datetime(:started, '-5 seconds')
          AND datetime(ch.call_date) <= datetime(:ended, '+120 seconds')
        ORDER BY abs(julianday(ch.call_date) - julianday(:ended)) ASC LIMIT 1
    """), {"lead_id": row["lead_id"],
           "started": str(started).replace("T", " ").replace("Z", ""),
           "ended": str(ended).replace("T", " ").replace("Z", "")}).first()
    return str(result[0]) if result and result[0] else None


@router.get("/summary")
def recording_summary(db: Session = Depends(get_db)):
    """Small inventory summary; no customer-identifying contact details."""
    total_calls = db.execute(text("SELECT COUNT(*) FROM call_results")).scalar() or 0
    root = _recordings_root()
    count, total_bytes, total_files, tiny_or_quarantined = 0, 0, 0, 0
    by_day: dict[str, int] = {}
    if root.is_dir():
        for path in root.rglob("audio.ogg"):
            try:
                if not path.is_file():
                    continue
                total_files += 1
                size = path.stat().st_size
                if "quarantine" in path.parts or size < 5 * 1024:
                    tiny_or_quarantined += 1
                    continue
                count += 1
                total_bytes += size
                day = path.parent.parent.name
                by_day[day] = by_day.get(day, 0) + 1
            except OSError:
                continue
    quarantined_named_files = 0
    quarantine_dir = root / "quarantine"
    if quarantine_dir.is_dir():
        quarantined_named_files = sum(1 for p in quarantine_dir.rglob("*") if p.is_file() and p.suffix.lower() in {".ogg", ".wav", ".mp3", ".m4a"})
    return {
        "schema": "purity.recording-agent.v1", "storage": "private_vps",
        "recordings_root_exposed": False, "call_records": int(total_calls),
        "audio_recordings": count, "audio_files_total": total_files,
        "tiny_or_quarantined_audio_files": tiny_or_quarantined,
        "quarantined_files": quarantined_named_files,
        "audio_size_mb": round(total_bytes / 1048576, 2),
        "days": [{"date": k, "recordings": v} for k, v in sorted(by_day.items(), reverse=True)[:45]],
        "search_endpoint": "/api/v1/recordings/search",
        "audio_endpoint_pattern": "/api/v1/recordings/{call_ref}/audio",
        "authentication": "Authorization: Bearer <RECORDING_AGENT_API_TOKEN or OUTREACH_STATUS_API_TOKEN>",
    }


@router.get("/search")
def search_recordings(
    q: str = Query(default="", max_length=200, description="Search company, city, call summary, outcome, or transcript"),
    from_date: date | None = None, to_date: date | None = None,
    outcome: str = "", city: str = "", connected: bool | None = None,
    include_transcript: bool = False, sort_by: str = "started_at",
    sort_order: str = "desc", limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0, le=100000),
    db: Session = Depends(get_db),
):
    """Search and order call records; transcript text is opt-in."""
    if from_date and to_date and from_date > to_date:
        raise HTTPException(422, "from_date must be on or before to_date")
    if sort_by not in SORT_COLUMNS:
        raise HTTPException(422, "sort_by must be started_at, duration_seconds, outcome, or city")
    direction = sort_order.lower()
    if direction not in {"asc", "desc"}:
        raise HTTPException(422, "sort_order must be asc or desc")
    where, params = ["1=1"], {}
    if from_date:
        where.append("COALESCE(cr.started_at, cr.created_at) >= :from_utc")
        params["from_utc"] = _utc_boundary(from_date)
    if to_date:
        where.append("COALESCE(cr.started_at, cr.created_at) < :to_utc")
        params["to_utc"] = _utc_boundary(to_date + timedelta(days=1))
    if outcome.strip():
        where.append("upper(COALESCE(cr.outcome, '')) = :outcome")
        params["outcome"] = outcome.strip().upper()
    if city.strip():
        where.append("lower(COALESCE(l.city, cr.city, '')) LIKE :city")
        params["city"] = "%" + city.strip().lower() + "%"
    if connected is not None:
        where.append("cr.connected = :connected")
        params["connected"] = 1 if connected else 0
    if q.strip():
        where.append("""(
            lower(COALESCE(l.company, '')) LIKE :q
            OR lower(COALESCE(l.city, cr.city, '')) LIKE :q
            OR lower(COALESCE(cr.summary, '')) LIKE :q
            OR lower(COALESCE(cr.outcome, '')) LIKE :q
            OR EXISTS (
                SELECT 1 FROM call_history ch WHERE ch.lead_id = cr.lead_id
                  AND ch.call_transcript IS NOT NULL
                  AND datetime(ch.call_date) >= datetime(COALESCE(cr.started_at, cr.created_at), '-5 seconds')
                  AND datetime(ch.call_date) <= datetime(COALESCE(cr.ended_at, cr.started_at, cr.created_at), '+120 seconds')
                  AND lower(ch.call_transcript) LIKE :q
            )
        )""")
        params["q"] = "%" + q.strip().lower() + "%"
    clause = " AND ".join(where)
    total = db.execute(text(f"""
        SELECT COUNT(*) FROM call_results cr
        LEFT JOIN b2b_leads l ON l.id = cr.lead_id WHERE {clause}
    """), params).scalar() or 0
    sql = f"""
        SELECT cr.call_id, cr.lead_id, l.company AS lead_name,
               COALESCE(l.city, cr.city) AS city, cr.business_type,
               cr.started_at, cr.ended_at, cr.duration_seconds, cr.connected,
               cr.reached_decision_maker, cr.outcome, cr.summary,
               cr.recording_path, cr.created_at
        FROM call_results cr LEFT JOIN b2b_leads l ON l.id = cr.lead_id
        WHERE {clause}
        ORDER BY {SORT_COLUMNS[sort_by]} {direction.upper()}, cr.id DESC
        LIMIT :limit OFFSET :offset
    """
    params.update({"limit": limit, "offset": offset})
    rows = db.execute(text(sql), params).mappings().all()
    results = []
    for row in rows:
        audio = _audio_path(row)
        item = {
            "call_ref": row["call_id"], "lead_id": row["lead_id"],
            "lead_name": row["lead_name"], "city": row["city"],
            "business_type": row["business_type"], "started_at": row["started_at"],
            "ended_at": row["ended_at"], "duration_seconds": row["duration_seconds"],
            "connected": bool(row["connected"]) if row["connected"] is not None else None,
            "reached_decision_maker": bool(row["reached_decision_maker"]) if row["reached_decision_maker"] is not None else None,
            "outcome": row["outcome"], "summary": row["summary"],
            "recording_available": audio is not None,
            "audio_url": f"/api/v1/recordings/{row['call_id']}/audio" if audio else None,
        }
        if include_transcript:
            transcript = _transcript_for_call(db, row)
            item["transcript"] = transcript[:12000] if transcript else None
            item["transcript_truncated"] = bool(transcript and len(transcript) > 12000)
        results.append(item)
    return {
        "schema": "purity.recording-agent.v1", "count": len(results),
        "total_matches": int(total), "limit": limit, "offset": offset,
        "has_more": offset + len(results) < int(total),
        "filters": {"q": q, "from_date": from_date.isoformat() if from_date else None,
                    "to_date": to_date.isoformat() if to_date else None,
                    "outcome": outcome or None, "city": city or None,
                    "connected": connected, "include_transcript": include_transcript,
                    "sort_by": sort_by, "sort_order": direction},
        "results": results,
    }


@router.get("/{call_ref}/audio")
def get_recording_audio(call_ref: str, db: Session = Depends(get_db)):
    """Stream one exact call recording after authenticated call-ref lookup."""
    if not CALL_REF_RE.fullmatch(call_ref):
        raise HTTPException(404, "recording not found")
    row = db.execute(text("""
        SELECT call_id, started_at, created_at, recording_path
        FROM call_results WHERE call_id = :call_ref LIMIT 1
    """), {"call_ref": call_ref}).mappings().first()
    if not row:
        raise HTTPException(404, "recording not found")
    path = _audio_path(row)
    if path is None:
        raise HTTPException(404, "recording not found")
    return FileResponse(
        path=str(path), media_type="audio/ogg", filename=f"{call_ref}.ogg",
        headers={"Cache-Control": "private, no-store",
                 "X-Content-Type-Options": "nosniff",
                 "Content-Disposition": f'inline; filename="{call_ref}.ogg"'},
    )
