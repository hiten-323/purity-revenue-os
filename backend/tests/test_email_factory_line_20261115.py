# 1 Dec 2026 hardening: updated to Hiten-approved 28 Nov copy (1:10/1:25 PM IST, commit fde7f6f: direct terms only, 25% trade + 5% cash; no bare 30%).
"""15 Nov 2026 8:50 PM IST, Hiten: every outreach EMAIL says
"Direct factory rates, up to 30% off. No middleman, so more of the margin goes to you, our partner."
Once per email, near the offer; email only; copy rules still hold."""
import re, types
import pytest
from app.services import outreach_engine as oe
from app.services.email_factory_line import FACTORY_RATES_LINE as L, add_factory_line, has_factory_line
from app.services.wording_gate import check as wording_check


class _L(types.SimpleNamespace):
    def __getattr__(self, name):
        return None


def _lead(div="distributor", company="Acme Traders", city="Ludhiana", **kw):
    return _L(id=999002, division=div, company=company, city=city, contact_name="",
              segment="corporate", email="x@example.in", email_opens=0, **kw)


def _rules(subject, body):
    low = (subject + "\n" + body).lower()
    assert body.count(L) == 1, body
    assert "100%" not in low and "no moq" not in low
    # 19 Nov 2026 directive (business_contact.py): +91 98555… is the official founder WhatsApp; it may only appear on a WhatsApp line
    for ln in body.splitlines():
        if "+91 98555" in ln:
            assert "whatsapp" in ln.lower(), ln
    for ln in body.splitlines():
        if re.search(r"ultra\s*blend", ln, re.I):
            assert not re.search(r"\bpure\b", ln, re.I), ln
    ok, why = wording_check(subject, body)
    assert ok, why


def test_line_text_is_exact():
    assert L == "Direct factory rates from Pure Pantry Provisions: no middleman, transparent segment commercial terms (wholesale MOQ 12 jars; freight at actuals, borne by the buyer)."


@pytest.mark.parametrize("div", ["distributor", "retail_kirana", "supermarket", "corporate_office",
                                 "hotel", "cafe", "gifting", "unknown", "caterer"])
@pytest.mark.parametrize("sent,days", [(0, None), (1, 8), (2, 15), (3, 30)])
def test_build_draft_has_line_once(div, sent, days):
    d = oe.build_draft(_lead(div=div), {}, sent, False, days, "Regards,\nHiten Jain")
    _rules(d["subject"], d["body"])
    assert not d["forbidden_phrases_leaked"]


def test_retail_and_distributor_keep_30pct_margin_line():
    assert "8% trade discount" in oe.margin_line("distributor") and "2% cash discount" in oe.margin_line("distributor") and "30%" not in oe.margin_line("distributor")
    assert "20% retailer margin" in oe.margin_line("retail") and "80% of MRP" in oe.margin_line("retail")


def test_caterer_intro_line_replaces_old_offer_bullet():
    _, b = oe.caterer_intro("Kartik Caterers")
    assert "• " + L in b or "\u2022 " + L in b
    assert "When you buy directly from us" not in b
    assert b.count(L) == 1 and "30% off" not in b.lower() and "30% margin" not in b.lower()


def test_intro_line_sits_after_pitch_paragraph():
    d = oe.build_draft(_lead(div="hotel"), {}, 0, False, None, "SIG")
    paras = d["body"].split("\n\n")
    i = paras.index(L)
    assert paras[i - 1].startswith("Purity Beans is")


def test_followup_line_sits_after_offer_bullets():
    d = oe.build_draft(_lead(), {}, 1, False, 8, "SIG")
    lines = d["body"].splitlines()
    i = lines.index(L)
    assert lines[i - 2].startswith("\u2022") and lines[i + 1] == ""


def test_legacy_pitch_body(monkeypatch):
    from app.services import email_sender as es
    monkeypatch.setattr(oe, "build_draft", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("engine down")))
    for div in ("distributor", "retail_kirana", "corporate_office", "hotel"):
        s, b = es.generate_b2b_pitch_email(_lead(div=div))
        _rules(s, b)
        assert "Corporate pricing: up to 30% off." not in b


def test_followup_endpoint_emails():
    from app.api.endpoints import _followup_email
    for div in ("distributor", "horeca", "corporate", "government", "other"):
        for opens in (0, 2):
            l = _lead(div=div); l.email_opens = opens
            s, b = _followup_email(l, 4)
            _rules(s, b)
            assert b.index(L) < b.index("Regards,")


def test_catalogue_and_preview_and_warm():
    from app.services.call_intelligence import catalogue_followup as cf
    _rules("Purity Beans catalogue", cf._body("Acme"))
    from app.services.email_verifier import generate_email_preview
    p = generate_email_preview(_lead(div="corporate"))
    _rules(p["subject"], p["body"])
    from app.services import warm_followup as wf
    assert wf.FACTORY_LINE == L


def test_export_body_has_line():
    from pathlib import Path
    src = (Path(__file__).resolve().parents[1] / "scripts" / "export_send.py").read_text()
    body = src.split("BODY='''", 1)[1].split("'''", 1)[0]
    # 1 Dec 2026: direct buyer terms are domestic only, never export (CALL_CONSTRAINTS, 28 Nov) -> export body must NOT carry the domestic line
    assert L not in body and "25% trade" not in body and "30%" not in body


def test_add_factory_line_placement_and_idempotent():
    b = ("Dear Sir/Madam,\n\nFollowing up on my note.\n\nWhen bought directly from us, you get up to 30% off MRP."
         "\n\nShall I send pricing?\n\nRegards,\nHiten Jain")
    nb = add_factory_line(b)
    assert nb.count(L) == 1 and "When bought directly" not in nb
    assert add_factory_line(nb) == nb
    b2 = ("Sir/Madam,\n\nWe make pure instant coffee.\n\nYou get 25% trade discount on list - up to 30% margin for you."
          "\n\nFSSAI licensed.\n\nReply rate.\n\nHiten Jain\nPurity Beans")
    p = add_factory_line(b2).split("\n\n")
    assert p[p.index(L) - 1].startswith("You get 25% trade discount")
    assert add_factory_line("Following up on sample") == "Following up on sample"
    assert has_factory_line(add_factory_line("Hi there,\n\nWe would love to supply coffee to X.\n\nBest,\nHiten Jain"))


def test_whatsapp_and_voice_untouched():
    from pathlib import Path
    base = Path(__file__).resolve().parents[1] / "app" / "services"
    assert "email_factory_line" not in (base / "wa_template_router.py").read_text()
    from app.services import outreach_templates as ot
    for seg, t in ot.TEMPLATES.items() if hasattr(ot, "TEMPLATES") else []:
        assert L not in str(t.get("whatsapp", ""))
