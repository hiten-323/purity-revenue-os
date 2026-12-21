"""Opener/script variants and epsilon-greedy selection.

A variant is an *angle* for the line after the statutory AI disclosure. The
disclosure itself (founder_call_pipeline.opening_for / script_discloses) is
never varied. Only founder-approved variants are ever selected:

  * ``baseline`` is always approved (it is today's agent behaviour -- the
    profile's own context line, no override);
  * any other variant must be listed in CALL_OPENER_VARIANTS_APPROVED
    (comma-separated ids).

Selection (per business type, falling back to all calls):
  1. never repeat an opener already used with this lead, if an alternative
     exists;
  2. while any candidate has fewer than CALL_LESSON_MIN_CONNECTED connected
     calls, explore: pick the least-sampled one (no fake confidence);
  3. otherwise exploit the best Wilson lower bound on interest rate, except
     with probability CALL_VARIANT_EPSILON (default 0.2) pick at random.
The RNG is seeded by lead id + attempt so a retry of the same dispatch is
deterministic and tests are reproducible.
"""
from __future__ import annotations

import os
import random
from collections import defaultdict
from typing import Any

from app.services.call_intelligence.lessons import min_connected
from app.services.call_intelligence.taxonomy import POSITIVE_OUTCOMES
from app.services.outreach_intelligence.experience_store import wilson_lower_bound

SCRIPT_VARIANT = "purity-coffee-b2b/v1"

# 21 Oct: PM2 pins CALL_OPENER_* in its stored env, so a plain restart
# cannot change the experiment. Read these keys from backend/.env first.
def _cfg(key: str, default: str = "") -> str:
    if os.environ.get("PYTEST_CURRENT_TEST"):
        return os.environ.get(key, default)
    try:
        from dotenv import dotenv_values
        from pathlib import Path
        v = dotenv_values(Path(__file__).resolve().parents[3] / ".env").get(key)
        if v is not None:
            return v
    except Exception:
        pass
    return os.getenv(key, default)


# Only claims already permitted by founder_call_pipeline.CALL_CONSTRAINTS.
OPENER_VARIANTS: dict[str, dict[str, str]] = {
    "baseline": {
        "label": "Profile default context line",
        "instruction": "",
    },
    "question_first": {
        "label": "Ask about current coffee use before describing the product",
        "instruction": ("After the disclosure, do not pitch first. Ask one short "
                        "question about whether they use instant coffee today, "
                        "then describe Purity Beans only if they engage."),
    },
    "purity_claims": {
        "label": "Lead with the product facts",
        "instruction": ("After the disclosure, lead with the permitted product "
                        "facts in one sentence: clean instant coffee in glass "
                        "jars, India's Cleanest Instant Coffee, no fillers. Never "
                        "say 100%. Pure coffee / no chicory only for Purica, Purista, Bold, Prima. Ultra Blend is a rich agglomerated coffee that contains chicory. Then ask "
                        "if it could be useful for them."),
    },
    "sample_offer": {
        "label": "Lead with a no-obligation catalogue ask",
        "instruction": ("After the disclosure, offer to send the catalogue so they "
                        "can judge for themselves. Never offer samples, and never promise "
                        "a price or a delivery date."),
    },
    # Founder-approved E1 (2026-10-05): shorter spoken opener. Keeps statutory
    # AI disclosure + who/why in one short sentence + minute-ask only. No product
    # claims / rates / discounts before permission. Spoken text used when selected.
    "e1_short": {
        "label": "E1 shorter opener: disclosure + brief why + minute-ask only",
        "instruction": (
            "The spoken opening is already short (disclosure + brief why + minute ask). "
            "Do NOT add product claims, prices, factory rates, discounts, or certifications "
            "before they clearly give you a minute. After they agree, qualify briefly."
        ),
        "opening": (
            "Namaste, main Purity Beans ki taraf se AI assistant baat kar rahi hoon. "
            "Business coffee ke baare mein ek chhoti si baat karni thi - "
            "kya aapke paas ek minute hai?"
        ),
    },
    # E4 (founder-approved 2026-10-22): micro opener with persona name Vrini.
    # Disclosure (AI + Purity) kept; stock question only, no claims.
    "e4_micro": {
        "label": "E4 micro opener: Purity Beans se AI assistant Vrini",
        "instruction": (
            "The spoken opening already introduced you as Vrini, the Purity Beans AI assistant, "
            "asking whether they stock or use instant coffee. Wait for their answer. Do NOT re-introduce yourself. "
            "If they express interest or want details, offer to share the catalogue on WhatsApp. "
            "If they request a callback, decline, or express frustration, politely say one short goodbye line and record the outcome immediately."
        ),
        "opening": "नमस्ते जी, Purity Beans से Vrini बोल रही हूँ, AI assistant। क्या आप instant coffee use करते हैं?",
    },
    # E2 (founder-approved 2026-10-13): stock check. Disclosure + Purity Beans
    # instant coffee (glass jar, confirmed fact) + 20-second ask whether they
    # stock instant coffee. No distributor/brand relationship claimed.
    "e2_stock_check": {
        "label": "E2 stock-check opener: disclosure + product + 20-second stock question",
        "instruction": (
            "The spoken opening already asks whether they stock instant coffee. Wait for the answer. "
            "If yes, ask which brands sell best and offer the catalogue. Never offer samples. "
            "Do NOT claim any distributor or brand relationship, prices, discounts or certifications."
        ),
        "opening": (
            "Namaste, main Purity Beans ki AI assistant hoon. Hum glass jar mein instant coffee "
            "banate hain. Bas 20 second - kya aap instant coffee rakhte ya bechte hain?"
        ),
    },
    # E3 (founder-approved 2026-10-14): immediate hook, ~4 s. Disclosure first,
    # then the lead's city (when known), the stock question, one truthful
    # benefit. No margin / discount / offer figures (none confirmed), never
    # "100%", no chicory claim (Ultra Blend has chicory).
    "e3_hook": {
        "label": "E3 hook opener: disclosure + city + stock question + glass-jar benefit",
        "instruction": (
            "The spoken opening already asked whether they stock instant coffee. Wait for the answer. "
            "If yes or maybe, say we supply clean instant coffee in glass jars (India's Cleanest "
            "Instant Coffee) and offer the catalogue. Never offer samples. Direct buyer terms on retail jars and jar packs: "
            "20% trade discount + 5% cash discount on MRP (25% total for branded jars; bulk pricing separate on request). Never quote a flat 12% or superseded 25%+5% / 30% discount. No other "
            "margin, discount, offer or price, never say 100%, never claim no chicory for Ultra Blend (it is a rich agglomerated coffee that contains chicory)."
        ),
        "opening": (
            "Namaste, main Purity Beans ki AI assistant hoon. {city_q}{benefit}"
        ),
    },
    # e4_offer text updated 8 Dec 2026 12:22 IST (Hiten: "factory rates" IS allowed, only
    # "factory in Punjab" is banned; he wants the factory-rates pitch).
    # e4_offer (founder-approved 2026-12-08, Hiten: "Yes to a new AI call opener";
    # rollout left to us -> 50/50 A/B against e4_micro). Exact approved text.
    # Lead with the offer in the first seconds (84% of answered calls hung up
    # right after the greeting). Rollback: set OPENER_AB_E4OFFER_ENABLED = False.
    "e4_offer": {
        "label": "E4 offer opener: Vrini AI disclosure + factory rates / no middleman / full margin + sell/make question",
        "instruction": (
            "The spoken opening already introduced you as Vrini, the Purity Beans AI assistant, stated the trade terms "
            "(coffee direct at factory rates, no middleman in between, so the full margin is theirs) and asked whether they sell or make instant coffee. "
            "Wait for their answer. Do NOT re-introduce yourself and do NOT repeat the discount in your next line. "
            "If they express interest or want details, offer to share the catalogue on WhatsApp. "
            "If they request a callback, decline, or express frustration, politely say one short goodbye line and record the outcome immediately."
        ),
        "opening": "नमस्ते जी, Purity Beans से Vrini, AI assistant बोल रही हूँ। Coffee सीधे factory rates पर, बीच में कोई middleman नहीं, तो पूरा margin आपका। आपके यहाँ instant coffee बिकती है या बनती है?",
    },
    # e5_local (founder-approved 2026-12-09, Hiten t906u: "change hello to a more polite, friendly, playful yet
    # authoritative, yet realistic tone. It must be a North Indian agent, female"). Local touch (Abohar coffee
    # company) + AI disclosure + one simple question (are you the owner). No pitch, no claims. Replaces the e4_micro /
    # e4_offer A/B on every cold dial. Rollback: restore variants.py.bak_20261209_opener.
    "e5_local": {
        "label": "E5 local opener: Abohar coffee company + Vrini AI disclosure + owner question",
        "instruction": (
            "The spoken opening already introduced you as Vrini, the Purity Beans AI assistant from an Abohar coffee company, "
            "and asked if you are speaking with the owner. Wait for their answer. Do NOT re-introduce yourself and do NOT pitch yet. "
            "If they say yes (haan / ji / main hi hoon / boliye): in one short warm line ask if they use or stock instant coffee at their place, then follow the normal flow. "
            "If someone else decides (owner / GM / purchase): ask once who handles coffee purchase and for their direct or WhatsApp number, politely. "
            "If it is only a hello, repeat the owner question once, shorter and friendlier. "
            "If they request a callback, decline, or express frustration, politely say one short goodbye line and record the outcome immediately. "
            "Tone: polite, friendly, lightly playful yet confident."
        ),
        "opening": 'नमस्ते जी, अबोहर की coffee company Purity Beans से Vrini बोल रही हूँ, एक AI assistant। क्या आप ही यहाँ के मालिक हैं?',
    },
    # e6_terms (Hiten approved A/B 2026-12-20): local identity + concrete
    # terms hook (20% trade + 5% cash on MRP = 25% total, branded jars) +
    # stock question. Test vs e5_local, 300 dials/arm, then founder confirms.
    "e6_terms": {
        "label": "E6 terms opener: Abohar + Vrini AI + 25% total terms + stock question",
        "instruction": (
            "The spoken opening already introduced you as Vrini, the Purity Beans AI assistant "
            "from an Abohar coffee company, stated branded-jar terms (20% trade discount + 5% cash "
            "discount on MRP, 25% total) and asked whether they stock instant coffee. Wait for their "
            "answer. Do NOT re-introduce yourself and do NOT repeat the discount. If yes or maybe, "
            "offer the catalogue on WhatsApp. Bulk pricing is separate and quoted on request. "
            "If they request a callback, decline, or express frustration, say one short goodbye "
            "and record the outcome immediately. Tone: polite, friendly, confident."
        ),
        "opening": "नमस्ते जी, अबोहर की coffee company Purity Beans से Vrini बोल रही हूँ, एक AI assistant। हमारे branded jars पर MRP पर 20% trade और 5% cash discount, कुल 25% मिलता है। क्या आप instant coffee रखते हैं?",
    },
    # e7_factory (Hiten opener 2026-12-20 15:00 IST): his exact line, with
    # AI disclosure kept. A/B vs e5_local, 300 dials/arm from 2026-12-20.
    "e7_factory": {
        "label": "E7 factory opener: Purity Beans, direct factory pricing, margin to partners",
        "instruction": (
            "The spoken opening already introduced you as Vrini, the Purity Beans AI assistant, "
            "said you provide direct factory pricing giving the margin to partners, and asked "
            "whether they stock instant coffee. Wait for their answer. Do NOT re-introduce "
            "yourself. If yes or maybe, offer the catalogue on WhatsApp and explain branded-jar "
            "terms only if asked: 20% trade discount + 5% cash discount on MRP, 25% total; "
            "bulk pricing is separate and quoted on request. If they request a callback, "
            "decline, or express frustration, say one short goodbye and record the outcome."
        ),
        "opening": "Hi, I am Vrini, AI assistant, calling from Purity Beans. We provide direct factory pricing, giving the margin from middleman to our partners. Kya aap instant coffee rakhte hain?",
    },
}

_CITY_OK = __import__("re").compile(r"^[A-Za-z][A-Za-z .-]{1,24}$")


_DISTRIBUTOR_RE = __import__("re").compile(r"distribut|wholesal|stockist|super ?stockist|c ?& ?f", __import__("re").I)


def is_distributor(segment: str | None) -> bool:
    """True when segment represents a distributor/wholesaler/stockist lead."""
    return bool(segment and _DISTRIBUTOR_RE.search(segment))


def _benefit(segment: str | None) -> str:
    if is_distributor(segment):
        return "Hum Purity Beans instant coffee range distributors ko 20% trade discount + 5% cash discount on MRP, kul 25% (branded jars; bulk pricing alag, request par) par supply karte hain. MOQ 12 jars."
    return "Hum Purity Beans instant coffee range supply karte hain."


def _city_q(city: str | None) -> str:
    c = (city or "").strip().split(",")[0].strip()
    if c and _CITY_OK.match(c):
        return f"{c.title()} mein kya aap instant coffee rakhte hain? "
    return "Kya aap instant coffee rakhte hain? "



def opening_text(variant_id: str | None, city: str | None = None,
                 segment: str | None = None) -> str | None:
    """Spoken opening override for a variant, or None to use OPENING_DISCLOSURE.

    Only variants that define an ``opening`` key change what is heard first.
    Disclosure markers (AI + Purity) must remain in any opening text.
    """
    if not variant_id:
        return None
    entry = OPENER_VARIANTS.get(variant_id) or {}
    text = (entry.get("opening") or "").strip()
    if "{city_q}" in text:
        text = text.replace("{city_q}", _city_q(city))
    if "{benefit}" in text:
        text = text.replace("{benefit}", _benefit(segment))
    return text or None


# 4 Nov 2026 (Hiten "stop,fix all,resume" 14:14 IST, external audit): e4_micro
# on 100% of dials. baseline, e1_short and question_first are REMOVED from the
# rotation (they may not be re-enabled from .env); every selection returns
# PINNED_OPENER. Rollback: /opt/purity-revenue-os/backups/fix-b-e4micro-*/rollback.sh
PINNED_OPENER = "e4_micro"
# 17 Nov 2026 (Hiten): the only opener on every AI call (Vrini).
ALL_CALLS_OPENER = "e5_local"  # 9 Dec 2026 (Hiten t906u): was e4_micro
REMOVED_VARIANTS = frozenset({"baseline", "e1_short", "question_first"})

# 8 Dec 2026: opener A/B test. Hiten approved the new opener ("Yes to a new AI
# call opener") and left the rollout to us; we run it 50/50 against the current
# e4_micro greeting. Arm is chosen deterministically per lead (sha256 of a
# salted lead id), so every dial/retry to the same lead hears the same opener.
# The chosen id is returned as opener_variant, which the dial hooks store in
# call_results.opener_variant (exported to the learning ledger as `variant`).
# Kill switch / rollback: OPENER_AB_E4OFFER_ENABLED = False -> 100% e4_micro.
OPENER_AB_E4OFFER_ENABLED = True  # 14 Dec 2026 (TA caller check, Hiten approved via Vrini): T261208-opener restarted as 50/50 e5_local (arm A) vs e4_micro (arm B). Kill switch: False -> 100% e5_local. Was False since 9 Dec (t906u).
OPENER_AB_TEST_ID = "T261220-e7factory"
OPENER_AB_NEW = "e7_factory"  # 20 Dec 2026 Hiten: A/B e5_local vs e6_terms, 300 dials/arm then confirm winner.
OPENER_AB_SALT = "T261220-e7factory"


def opener_ab_arm(lead_id: int | None) -> str:
    """'B' (OPENER_AB_NEW = e4_micro) or 'A' (ALL_CALLS_OPENER = e5_local) for a lead; stable across attempts."""
    import hashlib
    h = hashlib.sha256(f"{OPENER_AB_SALT}:{lead_id}".encode("utf-8")).hexdigest()
    return "B" if int(h[:8], 16) % 2 else "A"


def approved_variants() -> list[str]:
    raw = _cfg("CALL_OPENER_VARIANTS_APPROVED", "")
    extra = [v.strip() for v in raw.split(",")
             if v.strip() in OPENER_VARIANTS and v.strip() not in REMOVED_VARIANTS]
    return [PINNED_OPENER] + [v for v in extra if v != PINNED_OPENER]


def epsilon() -> float:
    try:
        return min(1.0, max(0.0, float(_cfg("CALL_VARIANT_EPSILON", "0.2"))))
    except ValueError:
        return 0.2


def variant_stats(rows, business_type: str | None) -> dict[str, dict[str, Any]]:
    seg = [r for r in rows if business_type and r.business_type == business_type]
    use = seg if seg else list(rows)
    agg: dict[str, dict[str, int]] = defaultdict(lambda: {"connected": 0, "wins": 0, "attempts": 0})
    for r in use:
        v = r.opener_variant or "baseline"
        agg[v]["attempts"] += 1
        if r.connected:
            agg[v]["connected"] += 1
            if (r.outcome or "") in POSITIVE_OUTCOMES:
                agg[v]["wins"] += 1
    return {k: {**v, "wilson_lb": wilson_lower_bound(v["wins"], v["connected"])}
            for k, v in agg.items()}


def _learned_prior(variant: str) -> float:
    try:
        from app.services import learning_adaptation as _la
        return _la.opener_prior(variant)
    except Exception:  # noqa: BLE001
        return 1.0


def select_opener(*, lead_id: int | None, attempt: int, rows,
                  business_type: str | None, used_with_lead: list[str] | None = None,
                  approved: list[str] | None = None,
                  eps: float | None = None) -> dict[str, Any]:
    # 17 Nov 2026 22:24 IST (Hiten, call audit, via B-B OUTREACH): "All the
    # calls should get vrini opener". The opener split / A-B is stopped: every
    # selection returns ALL_CALLS_OPENER (e4_micro, the Vrini opener), whatever
    # .env CALL_OPENER_* says and whatever was used with the lead before.
    # Opener text is unchanged. Rollback:
    # /opt/purity-revenue-os/backups/call-audit-opener-rotation-20261117-2228/rollback.sh
    if ALL_CALLS_OPENER in OPENER_VARIANTS:
        stats = variant_stats(rows, business_type)
        chosen = ALL_CALLS_OPENER
        mode = "all_calls_vrini_17nov"
        ab_arm = None
        if (OPENER_AB_E4OFFER_ENABLED and lead_id is not None
                and OPENER_AB_NEW in OPENER_VARIANTS):
            ab_arm = opener_ab_arm(lead_id)
            if ab_arm == "B":
                chosen = OPENER_AB_NEW
            mode = f"opener_ab_{OPENER_AB_TEST_ID}_{ab_arm}"
        cands_ab = [ALL_CALLS_OPENER] + ([OPENER_AB_NEW] if ab_arm else [])
        return {
            "opener_variant": chosen,
            "script_variant": SCRIPT_VARIANT,
            "instruction": OPENER_VARIANTS[chosen]["instruction"],
            "opening": opening_text(chosen),
            "mode": mode,
            "candidates": cands_ab,
            "stats": {v: stats.get(v, {"connected": 0, "wins": 0,
                                       "attempts": 0, "wilson_lb": None})
                      for v in cands_ab},
            "ab_test": OPENER_AB_TEST_ID if ab_arm else None,
            "ab_arm": ab_arm,
            "threshold_connected": min_connected(),
            # 1 Dec 2026 (Hiten t368u): learned opener prior from the Daily Sales
            # Learning Loop - ADVISORY ONLY, logged for review. The opener stays
            # pinned to e4_micro (Vrini, 17 Nov); this never changes the choice.
            "learned_prior": _learned_prior(ALL_CALLS_OPENER),
        }
    # 13 Nov 2026 (Hiten): adaptation re-enabled. A pin is opt-in via
    # CALL_OPENER_PINNED; otherwise the approved set is explored/exploited
    # from measured results, per segment. (Unreachable since 17 Nov - see above.)
    pinned = (_cfg("CALL_OPENER_PINNED", "") or "").strip()
    approved = [pinned] if pinned in OPENER_VARIANTS else (approved or approved_variants())
    used = set(used_with_lead or [])
    cands = [v for v in approved if v not in used] or list(approved)
    stats = variant_stats(rows, business_type)
    rng = random.Random(f"{lead_id}:{attempt}")
    eps = epsilon() if eps is None else eps
    threshold = min_connected()

    def conn(v):
        return stats.get(v, {}).get("connected", 0)

    # 21 Oct (founder-approved): a primary arm (E1 short opener) takes
    # CALL_OPENER_PRIMARY_SHARE of calls; the rest stay as control. Rollback:
    # remove CALL_OPENER_PRIMARY from .env (falls back to the bandit below).
    primary = (_cfg("CALL_OPENER_PRIMARY", "") or "").strip()
    try:
        share = min(1.0, max(0.0, float(_cfg("CALL_OPENER_PRIMARY_SHARE", "0.8"))))
    except ValueError:
        share = 0.8
    # 4 Nov 2026 (Hiten via B-B OUTREACH 08:08 IST): at a 100% primary share the
    # primary opener is used on every dial, even with a lead that already heard
    # it (a no-answer or a hang-up inside the greeting must not fall back to
    # baseline). Rollback: set CALL_OPENER_PRIMARY_SHARE below 1.
    if pinned and pinned in approved:
        choice, mode = pinned, "pinned_env"
    elif primary and primary in approved and share >= 1.0:
        choice, mode = primary, "primary_arm_100"
    elif primary and primary in cands and len(cands) > 1:
        if rng.random() < share:
            choice, mode = primary, "primary_arm"
        else:
            others = sorted(v for v in cands if v != primary)
            choice, mode = rng.choice(others), "control_arm"
    elif len(cands) == 1:
        choice, mode = cands[0], "only_candidate"
    elif any(conn(v) < threshold for v in cands):
        low = min(conn(v) for v in cands)
        pool = [v for v in cands if conn(v) == low]
        choice, mode = rng.choice(sorted(pool)), "explore_below_threshold"
    elif rng.random() < eps:
        choice, mode = rng.choice(sorted(cands)), "explore_epsilon"
    else:
        choice = max(cands, key=lambda v: (stats[v]["wilson_lb"] or 0.0, v))
        mode = "exploit"
    return {
        "opener_variant": choice,
        "script_variant": SCRIPT_VARIANT,
        "instruction": OPENER_VARIANTS[choice]["instruction"],
        "opening": opening_text(choice),
        "mode": mode,
        "candidates": cands,
        "stats": {v: stats.get(v, {"connected": 0, "wins": 0, "attempts": 0, "wilson_lb": None})
                  for v in cands},
        "threshold_connected": threshold,
    }
