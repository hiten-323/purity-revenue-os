"""First 100 Paying B2B Customers API router."""
from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.api.auth import require_api_admin
from app.database.database import get_db
from app.services import first_100_customers as f100

router = APIRouter(
    prefix="/first-100",
    tags=["first-100-customers"],
    dependencies=[Depends(require_api_admin)],
)


class StageDraftsBody(BaseModel):
    limit: int = Field(default=15, ge=1, le=50)
    dry_run: bool = True


@router.get("/scoreboard")
def get_first_100_scoreboard(db: Session = Depends(get_db)):
    return f100.scoreboard(db)


@router.get("/daily-sprint")
def get_first_100_daily_sprint(
    limit_calls: int = Query(default=20, ge=1, le=100),
    limit_emails: int = Query(default=20, ge=1, le=100),
    db: Session = Depends(get_db),
):
    return f100.daily_sprint(db, limit_calls=limit_calls, limit_emails=limit_emails)


@router.get("/objections")
def get_first_100_objections(db: Session = Depends(get_db)):
    return f100.objection_playbook(db)


@router.get("/stress-test")
def get_first_100_stress_test(
    segment: str = Query(default="horeca"),
    db: Session = Depends(get_db),
):
    return f100.stress_test_offer(db, segment=segment)


@router.post("/stage-drafts")
def post_first_100_stage_drafts(body: StageDraftsBody, db: Session = Depends(get_db)):
    return f100.stage_compliant_drafts(db, limit=body.limit, dry_run=body.dry_run)
