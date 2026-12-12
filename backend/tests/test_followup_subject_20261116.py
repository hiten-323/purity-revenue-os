# 1 Dec 2026 hardening: updated to Hiten-approved 28 Nov copy (1:10/1:25 PM IST, commit fde7f6f: direct terms only, 25% trade + 5% cash; no bare 30%).
"""16 Nov 2026 10:08 PM IST, Hiten (card): every DOMESTIC follow-up subject becomes exactly the domestic
subject, no business name. Export follow-ups, in-thread "Re:" replies/nudges and all bodies unchanged."""
from types import SimpleNamespace

import pytest

from app.services import outreach_engine as oe

NEW = "Direct factory rates (25% trade + 5% cash): Purity Beans instant coffee"


class _L(SimpleNamespace):
    def __getattr__(self, name):
        return None


def _lead(division="hotel", company="Hotel Test Grand", **kw):
    base = dict(id=1, company=company, division=division, region="Punjab", lead_source="maps",
                contact_name="Raj Kumar", city="Ludhiana", email="a@b.in")
    base.update(kw)
    return _L(**base)


EXPORTS = [{"division": "exporter"}, {"segment": "export"}, {"lead_source": "export_bot"}, {"country": "UAE"}]


@pytest.mark.parametrize("sent,days", [(1, 5), (1, 10), (2, 30)])  # followup_1, followup_2, founder_note
def test_engine_followups_domestic(sent, days):
    for div, co in (("hotel", "Hotel Test Grand"), ("distributor", "Modern Traders"), ("caterer", "SS Caterers")):
        d = oe.build_draft(_lead(div, co), {}, sent, False, days, "H")
        assert d["stage"] in ("followup_1", "followup_2", "founder_note")
        assert d["subject"] == NEW and co not in d["subject"]


@pytest.mark.parametrize("sent,days", [(1, 5), (1, 10), (2, 30)])
def test_engine_followups_export_unchanged(sent, days):
    for kw in EXPORTS:
        kw = dict(kw); div = kw.pop("division", "distributor")
        d = oe.build_draft(_lead(div, "Global Exim", **kw), {}, sent, False, days, "H")
        assert d["subject"] != NEW and "Global Exim" in d["subject"]


def test_engine_bodies_unchanged(monkeypatch):
    lead = _lead("distributor", "Modern Traders")
    new = [oe.build_draft(lead, {}, s, False, dd, "H") for s, dd in ((1, 5), (1, 10), (2, 30))]
    monkeypatch.setattr(oe, "domestic_followup_subject", lambda l, cur: cur)
    old = [oe.build_draft(lead, {}, s, False, dd, "H") for s, dd in ((1, 5), (1, 10), (2, 30))]
    for a, b in zip(new, old):
        assert a["body"] == b["body"] and a["subject"] == NEW and b["subject"] != NEW


def test_engine_reply_in_thread_unchanged():
    lead = _lead("hotel", "Hotel Oscar")
    old = "Hotel Oscar: fallback coffee brand, up to 30% margin"
    assert oe.build_draft(lead, {}, 1, True, 2, "H", last_subject=old)["subject"] == "Re: " + old


def test_helper_rules():
    assert oe.domestic_followup_subject(_lead(), "Following up — X") == NEW
    assert oe.domestic_followup_subject(_lead(), "Re: anything") == "Re: anything"
    assert oe.domestic_followup_subject(_lead(), "RE: anything") == "RE: anything"
    assert oe.domestic_followup_subject(_lead("exporter"), "Following up — X") == "Following up — X"


def _warm(stage, lead, monkeypatch):
    from app.services import warm_followup as wf
    return wf.compose(lead, "interested", transcript="", summary="", stage=stage)


@pytest.mark.parametrize("stage", ["followup", "warm_reopen"])
def test_warm_followups_domestic(stage, monkeypatch):
    m = _warm(stage, _lead("hotel", "Hotel Test Grand"), monkeypatch)
    assert m["subject"] == NEW


@pytest.mark.parametrize("stage", ["warm_nudge_1", "warm_nudge_2"])
def test_warm_re_nudges_unchanged(stage, monkeypatch):
    m = _warm(stage, _lead("hotel", "Hotel Test Grand"), monkeypatch)
    assert m["subject"] == "Re: Purity Beans for Hotel Test Grand"


@pytest.mark.parametrize("stage", ["followup", "warm_reopen", "warm_nudge_1"])
def test_warm_export_and_bodies_unchanged(stage, monkeypatch):
    from app.services import warm_followup as wf
    m = _warm(stage, _lead("exporter", "Global Exim"), monkeypatch)
    assert m["subject"] != NEW and "Global Exim" in m["subject"]
    dom = _warm(stage, _lead("hotel", "Hotel Test Grand"), monkeypatch)
    monkeypatch.setattr(oe, "domestic_followup_subject", lambda l, cur: cur)
    old = _warm(stage, _lead("hotel", "Hotel Test Grand"), monkeypatch)
    assert dom["body"] == old["body"]


def _profile(cat):
    return SimpleNamespace(category=cat)


@pytest.mark.parametrize("touch", ["nudge", "proof", "ask", "breakup"])
def test_smart_outreach_followups(touch, monkeypatch):
    from app.services import smart_outreach as so
    s, b = so.render_email(_lead("hotel", "Hotel Test Grand"), _profile("HOTEL"), 2, touch=touch)
    assert s == NEW
    se, be = so.render_email(_lead("exporter", "Global Exim"), _profile("DISTRIBUTOR"), 2, touch=touch)
    assert se != NEW
    s0, b0 = so._render_email_copy(_lead("hotel", "Hotel Test Grand"), _profile("HOTEL"), 2, touch=touch)
    assert b == b0 and s0 != NEW


def test_smart_outreach_intro_domestic_now_new_subject():
    # 16 Nov 2026 10:24 PM IST (Hiten, card t112s540): older intro subjects switch too.
    from app.services import smart_outreach as so
    s, b = so.render_email(_lead("distributor", "Modern Traders"), _profile("DISTRIBUTOR"), 1, touch="intro")
    s0, b0 = so._render_email_copy(_lead("distributor", "Modern Traders"), _profile("DISTRIBUTOR"), 1, touch="intro")
    assert s == "Direct factory pricing on Purity Beans instant coffee" and s0 == "Distribution partnership — Purity Beans" and b == b0


def test_new_subject_passes_gates():
    from app.services.auto_send import content_check
    assert content_check(NEW, "Hello")[0] == "OK"
