"""Outreach business number guards.

History: 14-15 Nov 2026 the founder WhatsApp number was treated as retired from outreach.
1 Dec 2026 hardening update: superseded by Hiten's 19 Nov 2026 commercial directive recorded in
app/services/business_contact.py -- BOTH numbers are active and official:
  - WhatsApp lines carry the founder WhatsApp (+91 98***3323),
  - phone / voice lines carry the business phone (+91 90***8495).
These tests pin that directive instead of the retired-number rule.
"""
import pathlib
import re

from app.services import business_contact as bc

ROOT = pathlib.Path(__file__).resolve().parents[1]
WA = "+91 98555 93323"
BP = "+91 90849 58495"
WA_RE = re.compile(r"9\\D{0,2}8\\D{0,2}5\\D{0,2}5\\D{0,2}5\\D{0,2}9\\D{0,2}3\\D{0,2}3\\D{0,2}2\\D{0,2}3")
BP_RE = re.compile(r"9\\D{0,2}0\\D{0,2}8\\D{0,2}4\\D{0,2}9\\D{0,2}5\\D{0,2}8\\D{0,2}4\\D{0,2}9\\D{0,2}5")


def test_contact_constants_match_19_nov_directive():
    assert bc.WHATSAPP_PHONE == WA
    assert bc.BUSINESS_PHONE == BP
    assert bc.WHATSAPP_PHONE_DIGITS == WA[4:].replace(" ", "")
    assert bc.BUSINESS_PHONE_DIGITS == BP[4:].replace(" ", "")


def test_scrub_leaves_both_official_numbers_intact():
    for txt in (WA, BP, "WhatsApp " + WA, "Business phone: " + BP):
        assert bc.scrub_old_number(txt) == txt
        assert not bc.has_retired_number(txt)


def test_signature_uses_the_business_phone():
    src = (ROOT / "app/services/email_sender.py").read_text(encoding="utf-8")
    assert "Business phone: " + BP in src


def test_founder_whatsapp_number_only_on_whatsapp_lines_in_outreach_templates():
    src = (ROOT / "app/services/outreach_templates.py").read_text(encoding="utf-8")
    for ln in src.splitlines():
        if WA_RE.search(ln):
            assert re.search(r"whatsapp|wa\.me|wa_", ln, re.I), ln
