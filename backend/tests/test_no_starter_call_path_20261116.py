# 1 Dec 2026 hardening: updated to Hiten-approved 28 Nov copy (1:10/1:25 PM IST, commit fde7f6f: direct terms only, 25% trade + 5% cash; no bare 30%).
"""16 Nov 2026 2:20 PM IST (Hiten): "make sure it doesn't speak about any
starters or starter carton". Everything the backend feeds the call agent
(CALL_CONSTRAINTS as dispatched, and the call brief's objection notes) must
carry no "starter" / "स्टार्टर" wording, keep the direct factory rates line and
the approved margin lines, and never state a carton size, jar count or minimum
order. No test here dials, sends or talks to a provider.
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta

import pytest
from sqlalchemy.orm import sessionmaker

from app.database.database import Base
from app.models.models import B2BLead
from app.services import founder_call_pipeline as pipeline
from app.services import voice_quality
from app.services.call_intelligence import brief as B
from app.services.call_intelligence import variants as V
from app.services.call_intelligence.models import CallResult
from conftest import memory_engine

NO_STARTER = re.compile(r"starter|स्टार्टर|स्टारटर", re.I)
JAR_COUNT = re.compile(r"\b12[ -]?(glass )?jars?\b|carton of \d+|\d+-jar", re.I)


@pytest.fixture
def db():
    engine = memory_engine()
    Base.metadata.create_all(engine)
    s = sessionmaker(bind=engine)()
    yield s
    s.close()


def test_dispatched_call_constraints_have_no_starter():
    rendered = voice_quality.constraints_for_dispatch(pipeline.CALL_CONSTRAINTS)
    text = "\n".join(rendered)
    # 1 Dec 2026: Hiten 28 Nov (fde7f6f) made the Variety Box starter pack the only permitted starter offer
    # (never a sample). Any other "starter" wording is still refused.
    assert not NO_STARTER.search(text.replace("Starter pack: Offer the Variety Box starter pack", "").replace("Variety Box starter pack", ""))
    assert not re.search(r"\bsample", text.replace("Never call it a sample, and offer no samples", ""), re.I)
    assert not JAR_COUNT.search(text)
    # 1 Dec 2026: 28 Nov (fde7f6f) replaced the "Direct factory rates:" constraint with "Direct buyer terms ...".
    line = next(c for c in pipeline.CALL_CONSTRAINTS if c.startswith("Direct buyer terms"))
    assert "25% trade discount + 5% cash discount" in line
    assert "30%" not in line.replace("Never quote the old flat 30% discount or 'up to 30% off'", "")
    # 1 Dec 2026 9:02 PM IST (Hiten "Yes align"): "No MOQ" removed from CALL_CONSTRAINTS.
    assert "100%" not in line and "no moq" not in line.lower() and "no minimum order" not in line.lower()


def test_objection_playbook_has_no_starter():
    for key, how in B.OBJECTION_PLAYBOOK.items():
        assert not NO_STARTER.search(how), key
        assert not JAR_COUNT.search(how), key
        assert "100%" not in how, key
    for key in ("PRICE", "EXISTING_SUPPLIER", "MOQ"):
        assert "direct factory rates" in B.OBJECTION_PLAYBOOK[key]
        assert "Never state a carton size, jar count or minimum order" in B.OBJECTION_PLAYBOOK[key] \
            or "never state a carton size, jar count or minimum order" in B.OBJECTION_PLAYBOOK[key]
    assert "25% trade discount + 5% cash discount" in B.OBJECTION_PLAYBOOK["PRICE"] and "30%" not in B.OBJECTION_PLAYBOOK["PRICE"]


def test_rendered_brief_with_price_supplier_moq_objections_has_no_starter(db, monkeypatch):
    monkeypatch.setenv("CALL_OPENER_VARIANTS_APPROVED", "question_first,purity_claims")
    lead = B2BLead(phone="9000000001", company="Test Cafe NS", segment="cafe", city="Bathinda")
    db.add(lead)
    db.commit()
    for i, obj in enumerate(("PRICE", "EXISTING_SUPPLIER", "MOQ")):
        db.add(CallResult(call_id=f"ns-{i}", lead_id=lead.id, status="FINAL", source="voice_agent",
                          outcome="NOT_INTERESTED", connected=True, opener_variant="baseline",
                          script_variant=V.SCRIPT_VARIANT, business_type="cafe", hour_bucket="morning",
                          language="hi-Latn", objections=[obj], confidence="OBSERVED",
                          started_at=datetime.utcnow() - timedelta(days=3)))
    db.commit()
    b = B.build_call_brief(db, lead, now=datetime.utcnow())
    hows = " ".join(h["how"] for h in b["handle_objections"])
    assert {h["objection"] for h in b["handle_objections"]} >= {"PRICE", "EXISTING_SUPPLIER", "MOQ"}
    assert not NO_STARTER.search(hows)
    assert not NO_STARTER.search(b["prompt_block"])
    assert not NO_STARTER.search(B.dispatch_fields(b, "ref-ns")["call_brief"])
