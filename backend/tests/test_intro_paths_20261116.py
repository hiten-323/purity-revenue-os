# 1 Dec 2026 hardening: updated to Hiten-approved 28 Nov copy (1:10/1:25 PM IST, commit fde7f6f: direct terms only, 25% trade + 5% cash; no bare 30%).
"""16 Nov 2026 10:24 PM IST, Hiten (CRO card t112s540): "Yes, switch the older first-email subjects to the
new line too". smart_outreach intros and the run_bulk_outreach custom intro of a DOMESTIC lead use the
domestic subject; export intros keep their old subject; bodies unchanged."""
from types import SimpleNamespace

import pytest

from app.services import smart_outreach as so

NEW = "Direct factory rates (25% trade + 5% cash): Purity Beans instant coffee"
PRICING = "Direct factory pricing on Purity Beans instant coffee"  # smart_outreach distributor/wholesaler template
CATS = ["DISTRIBUTOR", "WHOLESALER", "RETAILER", "CAFE", "RESTAURANT", "CANTEEN", "HOSPITAL", "HORECA",
        "HOTEL", "CORPORATE", "PROCUREMENT", "UNKNOWN", "SUPERMARKET", "CATERER"]


class _L(SimpleNamespace):
    def __getattr__(self, name):
        return None


def _lead(division="hotel", company="Cafe Mocha", **kw):
    base = dict(id=1, company=company, division=division, region="Punjab", lead_source="maps",
                contact_name="Asha", city="Pune", email="a@b.in")
    base.update(kw)
    return _L(**base)


@pytest.mark.parametrize("cat", CATS)
def test_smart_outreach_intro_domestic(cat):
    p = SimpleNamespace(category=cat)
    s, b = so.render_email(_lead(cat.lower()), p, 1, touch="intro")
    s0, b0 = so._render_email_copy(_lead(cat.lower()), p, 1, touch="intro")
    assert s == (PRICING if cat in ("DISTRIBUTOR", "WHOLESALER") else NEW) and "Cafe Mocha" not in s
    assert "30%" not in s
    assert b == b0
    s1, _ = so.render_email(_lead(cat.lower()), p, 1)  # touch omitted, touch_number 1 = intro
    assert s1 == (PRICING if cat in ("DISTRIBUTOR", "WHOLESALER") else NEW)


def test_old_intro_subjects_were_replaced():
    cafe, _ = so._render_email_copy(_lead("cafe"), SimpleNamespace(category="CAFE"), 1, touch="intro")
    dist, _ = so._render_email_copy(_lead("distributor"), SimpleNamespace(category="DISTRIBUTOR"), 1, touch="intro")
    assert cafe == "Coffee for Cafe Mocha" and dist == "Distribution partnership — Purity Beans"


@pytest.mark.parametrize("kw", [{"division": "exporter"}, {"segment": "export"}, {"lead_source": "export_bot"},
                                {"country": "UAE"}])
def test_smart_outreach_intro_export_unchanged(kw):
    kw = dict(kw); div = kw.pop("division", "distributor")
    p = SimpleNamespace(category="DISTRIBUTOR")
    s, _ = so.render_email(_lead(div, "Global Exim", **kw), p, 1, touch="intro")
    s0, _ = so._render_email_copy(_lead(div, "Global Exim", **kw), p, 1, touch="intro")
    assert s == s0 == "Distribution partnership — Purity Beans"


class _Q:
    def __init__(self, leads): self._l = leads
    def filter(self, *a, **k): return self
    def all(self): return self._l


class _DB:
    def __init__(self, leads): self._l = leads
    def query(self, *a, **k): return _Q(self._l)
    def add(self, *a, **k): pass
    def commit(self): pass
    def rollback(self): pass
    def flush(self): pass


def _bulk(monkeypatch, leads):
    from app.services import email_sender as es
    seen = []
    def fake_build(to, name, company, subject, body):
        seen.append((company, subject, body))
        return SimpleNamespace(to_email=to, subject=subject, body_text=body)
    monkeypatch.setattr(es, "build_outreach_email", fake_build)
    monkeypatch.setattr(es, "send_email", lambda *a, **k: (_ for _ in ()).throw(AssertionError("no sends")))
    monkeypatch.setenv("ZOHO_APP_PASSWORD", "")
    try:
        es.run_bulk_outreach(_DB(leads), simulate=True, custom_body="Hi {contact_name},\nBody for {company}.")
    except AssertionError:
        raise
    except Exception:
        pass  # anything after the subject/body build (DB logging) is irrelevant here
    return seen


def test_run_bulk_outreach_custom_intro(monkeypatch):
    dom = _lead("hotel", "Hotel Test Grand", status="DISCOVERED")
    exp = _lead("exporter", "Global Exim", status="DISCOVERED")
    seen = _bulk(monkeypatch, [dom]) + _bulk(monkeypatch, [exp])  # one lead per run
    by = {c: (s, b) for c, s, b in seen}
    assert by["Hotel Test Grand"][0] == NEW
    assert by["Global Exim"][0] == "Premium Pantry Coffee Supply Proposal for Global Exim"
    assert by["Hotel Test Grand"][1] == "Hi Asha,\nBody for Hotel Test Grand."
