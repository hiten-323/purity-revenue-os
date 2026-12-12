# 1 Dec 2026 hardening: updated to Hiten-approved 28 Nov copy (1:10/1:25 PM IST, commit fde7f6f: direct terms only, 25% trade + 5% cash; no bare 30%).
"""14 Nov 2026 (Hiten 12:57 IST "Restore the 4 Nov caterer pitch"): caterer pitch restored, no generic fallback."""
import re, types
import pytest
from app.services import outreach_engine as oe
from app.services import caterer_guard as cg
from app.services.wording_gate import check as wording_check


class _L(types.SimpleNamespace):
    def __getattr__(self, name):      # any other lead field: empty
        return None


def _lead(div="caterer", company="Kartik Caterers", city="Patiala"):
    return _L(id=999001, division=div, company=company, city=city, contact_name="",
              segment="corporate", email="x@example.in")


def _draft(subject, body, ft="introduction", status="AUTO_APPROVED"):
    return types.SimpleNamespace(id=1, subject=subject, body=body, follow_up_type=ft, status=status, reason="")


@pytest.mark.parametrize("div", ["caterer", "catering", "catering_contractor", "event_catering"])
def test_caterer_divisions_get_caterer_pitch(div):
    assert oe.pitch_for(div).label == "Caterer"


def test_caterer_intro_copy_rules():
    d = oe.build_draft(_lead(), {}, 0, False, None, "SIG")
    s, b = d["subject"], d["body"]
    # 16 Nov 2026 (Hiten 9:16 PM IST): domestic intro subject replaces the caterer subject; body unchanged
    assert s == "Direct factory rates (25% trade + 5% cash): Purity Beans instant coffee"
    assert oe.CATERER_PITCH_MARKER in b
    assert "Ultra Blend (agglomerated): 80% coffee, 20% chicory" in b  # 28 Nov disclosure
    ub = [ln for ln in b.splitlines() if "Ultra Blend" in ln][0]
    assert "freeze" not in ub.lower()
    assert "Direct factory rates: 25% trade + 5% cash discount on Purity Beans jars and jar packs. No middleman, so more of the margin goes to you, our partner." in b and "+91 90849 58495" in b and "pure coffee" in b
    assert "30%" not in b
    low = (s + b).lower()
    assert "100%" not in low and "gst" not in low and "sample" not in low
    assert "I came across" not in b          # not the generic intro
    ok, why = wording_check(s, b)
    assert ok, why


def test_non_caterer_intro_unchanged():
    d = oe.build_draft(_lead(div="hotel", company="Hotel X"), {}, 0, False, None, "SIG")
    assert oe.CATERER_PITCH_MARKER not in d["body"] and d["subject"] == "Direct factory rates (25% trade + 5% cash): Purity Beans instant coffee"


def test_caterer_followup_is_not_an_intro():
    d = oe.build_draft(_lead(), {}, 1, False, 8, "SIG")
    assert d["stage"] != "intro" and oe.CATERER_PITCH_MARKER not in d["body"]


def test_guard_rewrites_generic_intro_for_unemailed_caterer():
    dr = _draft("Purity Beans instant coffee — Kartik Caterers", "Dear Sir/Madam,\nI came across ...")
    ok, why = cg.check_caterer_draft(_lead(), dr, prior_sends=0)
    assert not ok and dr.status == "DRAFT" and oe.CATERER_PITCH_MARKER in dr.body
    assert dr.subject == "Direct factory rates (25% trade + 5% cash): Purity Beans instant coffee"


def test_guard_blocks_second_intro_for_emailed_caterer():
    dr = _draft("Purity Beans instant coffee — Kartik Caterers", "generic")
    ok, _ = cg.check_caterer_draft(_lead(), dr, prior_sends=1)
    assert not ok and dr.status == "BLOCKED_COPY_MISMATCH"
    _, b = oe.caterer_intro("Kartik Caterers")
    dr2 = _draft("Coffee for your events: pure coffee, up to 30% off, Kartik Caterers", b)
    ok2, _ = cg.check_caterer_draft(_lead(), dr2, prior_sends=1)
    assert not ok2 and dr2.status == "BLOCKED_COPY_MISMATCH"


def test_guard_passes_caterer_pitch_and_followups_and_non_caterers():
    s, b = oe.caterer_intro("Kartik Caterers")
    assert cg.check_caterer_draft(_lead(), _draft(s, b), 0) == (True, "ok")
    assert cg.check_caterer_draft(_lead(), _draft("Following up — Purity Beans for X", "x", ft="nudge"), 1)[0]
    assert cg.check_caterer_draft(_lead(div="hotel"), _draft("Purity Beans instant coffee — H", "x"), 0)[0]


def test_generate_pitch_never_falls_back_to_generic_for_caterers(monkeypatch):
    from app.services import email_sender as es
    monkeypatch.setattr(oe, "build_draft", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("engine down")))
    monkeypatch.setattr(es, "_caterer_prior_sends", lambda lead: 0)
    s, b = es.generate_b2b_pitch_email(_lead())
    assert oe.CATERER_PITCH_MARKER in b and "I came across" not in b
    monkeypatch.setattr(es, "_caterer_prior_sends", lambda lead: 2)
    with pytest.raises(es.NoPitchError):
        es.generate_b2b_pitch_email(_lead())


# 14 Nov 2026 1:26 PM IST Hiten: "For caterers, we have both the options. As in glasses. And per kg packaging minus the jar cost."
PERKG = "Also available in bulk per-kg packs, priced lower since there's no jar cost"


def _perkg_lines(text):
    return [ln for ln in text.splitlines() if "per-kg" in ln]


def test_intro_has_perkg_line_after_glass_jar_bullet_without_price():
    d = oe.build_draft(_lead(), {}, 0, False, None, "SIG")
    lines = d["body"].splitlines()
    i = next(k for k, ln in enumerate(lines) if "sealed, food-grade glass jars" in ln)
    assert lines[i + 1] == "\u2022 " + PERKG + "."
    assert len(_perkg_lines(d["body"])) == 1
    assert not re.search(r"\d|rs\b|₹|%", lines[i + 1], re.I)
    ok, why = wording_check(d["subject"], d["body"])
    assert ok, why


def test_followup_has_perkg_line_next_to_glass_jar_bullet_without_price():
    d = oe.build_draft(_lead(), {}, 1, False, 8, "SIG")
    lines = d["body"].splitlines()
    i = next(k for k, ln in enumerate(lines) if "Sealed glass jars" in ln)
    assert lines[i + 1] == "\u2022 " + PERKG
    assert not re.search(r"\d|rs\b|₹|%", lines[i + 1], re.I)


def test_ultra_blend_line_never_says_pure():
    _, b = oe.caterer_intro("Kartik Caterers")
    ub = [ln for ln in b.splitlines() if "Ultra Blend" in ln]
    assert ub and all(not re.search(r"\bpure\b", ln, re.I) for ln in ub)
