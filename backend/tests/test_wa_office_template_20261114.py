"""Office WhatsApp template routing (Hiten 14 Nov 2026 18:37 IST)."""
from types import SimpleNamespace

import pytest

from app.services import wa_template_router as r


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    for k in ("WA_OFFICE_TEMPLATE_APPROVED", "WA_OFFICE_FLOW_ROUTED", "WA_OFFICE_TEMPLATE"):
        monkeypatch.delenv(k, raising=False)


def live(monkeypatch):
    monkeypatch.setenv("WA_OFFICE_TEMPLATE_APPROVED", "1")
    monkeypatch.setenv("WA_OFFICE_FLOW_ROUTED", "1")


OFFICE = {"division": "corporate_office", "segment": "corporate_office"}
SHOP = {"division": "retail_kirana", "segment": "grocery"}


def test_until_approved_everyone_keeps_the_current_template():
    assert r.template_for(OFFICE) == "pb_b2b_fullrange_hinglish"
    assert r.template_for(SHOP) == "pb_b2b_fullrange_hinglish"
    assert r.with_office({"pb_b2b_fullrange_hinglish"}) == {"pb_b2b_fullrange_hinglish"}


def test_approval_alone_is_not_enough(monkeypatch):
    monkeypatch.setenv("WA_OFFICE_TEMPLATE_APPROVED", "1")
    assert r.template_for(OFFICE) == "pb_b2b_fullrange_hinglish"


def test_flow_routing_alone_is_not_enough(monkeypatch):
    monkeypatch.setenv("WA_OFFICE_FLOW_ROUTED", "1")
    assert r.template_for(OFFICE) == "pb_b2b_fullrange_hinglish"


def test_live_office_lead_gets_office_template(monkeypatch):
    live(monkeypatch)
    assert r.template_for(OFFICE) == "pb_b2b_office_hinglish_v2"
    assert r.template_for(SimpleNamespace(division="facility_management", segment=None)) == "pb_b2b_office_hinglish_v2"
    assert r.template_for({"division": "hospital"}) == "pb_b2b_office_hinglish_v2"


def test_live_shop_and_horeca_keep_their_template(monkeypatch):
    live(monkeypatch)
    for lead in (SHOP, {"division": "distributor"}, {"division": "hotel", "segment": "horeca"},
                 {"division": "restaurant", "segment": "corporate"}, {"division": "caterer", "segment": "corporate"}):
        assert r.template_for(lead) == "pb_b2b_fullrange_hinglish", lead


def test_default_segment_corporate_alone_is_not_an_office(monkeypatch):
    live(monkeypatch)
    assert r.template_for({"division": "unknown", "segment": "corporate"}) == "pb_b2b_fullrange_hinglish"
    assert r.template_for({"division": "", "segment": "corporate_office"}) == "pb_b2b_office_hinglish_v2"


def test_idempotent(monkeypatch):
    live(monkeypatch)
    assert {r.template_for(OFFICE) for _ in range(5)} == {"pb_b2b_office_hinglish_v2"}


def test_allow_list_gains_office_template_only_when_live(monkeypatch):
    live(monkeypatch)
    assert r.with_office({"pb_b2b_fullrange_hinglish"}) == {"pb_b2b_fullrange_hinglish", "pb_b2b_office_hinglish_v2"}
    from app.services import auto_send
    assert "pb_b2b_office_hinglish_v2" in auto_send.wa_templates()


def test_auto_send_allow_list_unchanged_until_live():
    from app.services import auto_send
    assert "pb_b2b_office_hinglish_v2" not in auto_send.wa_templates()


def test_template_name_override(monkeypatch):
    live(monkeypatch)
    monkeypatch.setenv("WA_OFFICE_TEMPLATE", "pb_b2b_office_hinglish_v3")
    assert r.template_for(OFFICE) == "pb_b2b_office_hinglish_v3"


def test_queue_first_whatsapp_uses_router(monkeypatch, tmp_path):
    from app.services import klaviyo_sync, whatsapp_drafts
    created = []
    monkeypatch.setattr(whatsapp_drafts, "all_drafts", lambda: {})
    monkeypatch.setattr(whatsapp_drafts, "create", lambda lid, tpl, params: created.append(tpl) or "d1")
    monkeypatch.setenv("KLAVIYO_WA_AUTO_DRAFT", "1")
    lead = {"id": 99901, "company": "Acme Pvt Ltd", "division": "corporate_office"}
    klaviyo_sync.queue_first_whatsapp(lead)
    live(monkeypatch)
    klaviyo_sync.queue_first_whatsapp(lead)
    klaviyo_sync.queue_first_whatsapp({**lead, "division": "distributor"})
    assert created == ["pb_b2b_fullrange_hinglish", "pb_b2b_office_hinglish_v2", "pb_b2b_fullrange_hinglish"]
