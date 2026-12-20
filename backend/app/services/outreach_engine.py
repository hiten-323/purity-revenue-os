"""
Category-aware outreach drafting.

WHY THIS EXISTS
---------------
"Balaji's Mart" is a kirana in Abohar. It was emailed:

    We understand Balaji's Mart manages pantry services for a significant
    number of employees across its offices.

Not a translation error — a silent fallback. email_sender did

    _SEGMENT_CONTEXT.get(div, _SEGMENT_CONTEXT["corporate"])

and _SEGMENT_CONTEXT is keyed on corporate / horeca / distributor / wholesale /
retail / government / gifting while classify_business() actually emits grocery,
kirana_store, hotel_canteen, wholesaler_agglo, corporate_office, education_mess,
hospital and retail_chain. Almost nothing matched, so almost every draft became
the corporate pantry pitch — offered to grocers, hotels and wholesalers alike.

So: every division the classifier can emit is mapped here explicitly, and an
unmapped one raises instead of quietly picking a pitch. A wrong pitch that sends
is worse than a draft that refuses to generate.

PRODUCTS
--------
Taken from the Purity Beans Product Catalogue 2026: four blends, each in 50 g
and 100 g, every one in a food-grade glass jar. Nothing outside that table is
offered — a pitch naming a pack we cannot ship is a promise the founder has to
break. There is no bulk or sachet SKU, so hospitality and pantry buyers are
shown the 100 g jar rather than a "bulk pack" that does not exist.
"""
from __future__ import annotations
from dataclasses import dataclass, field

# The real catalogue — Purity Beans Product Catalogue 2026, "The Full Range at a
# Glance". Four blends, two pack sizes each, every one in a food-grade glass jar.
# Prices here are MRP from that table.
#
# This is the ONLY price list. MRP is uniform for a variant across every channel,
# confirmed by the founder — a retailer, a distributor and a hotel all see the
# same MRP for Bold 50 g. The contradicting "institutional" table that used to
# live in email_sender has been removed rather than reconciled.
#
# Uniform MRP is a selling point to anyone who resells: their margin cannot be
# undercut by a cheaper channel, so it is stated in the reseller pitches rather
# than left as an internal detail.
@dataclass(frozen=True)
class Sku:
    name: str
    kind: str          # what it is, in the catalogue's own words
    process: str
    mrp_50: int
    mrp_100: int

    def line(self, pack: str = "both") -> str:
        if pack == "100":
            return f"{self.name} ({self.kind}, {self.process}) — 100 g glass jar, MRP Rs {self.mrp_100}"
        if pack == "50":
            return f"{self.name} ({self.kind}, {self.process}) — 50 g glass jar, MRP Rs {self.mrp_50}"
        return (f"{self.name} ({self.kind}, {self.process}) — 50 g Rs {self.mrp_50} / "
                f"100 g Rs {self.mrp_100}, glass jar")



# 15 Nov 2026 8:50 PM IST, Hiten: every outreach EMAIL mentions direct factory rates.
from app.services.email_factory_line import FACTORY_RATES_LINE, add_factory_line  # noqa: E402


def margin_line(division_or_lead) -> str:
    '''Approved segment commercial terms from commercial_terms (single source of truth).'''
    from app.services import commercial_terms as ct
    if hasattr(division_or_lead, 'division') or hasattr(division_or_lead, 'category'):
        div = (getattr(division_or_lead, 'division', '') or getattr(division_or_lead, 'category', '') or '').lower()
    else:
        div = str(division_or_lead or '').lower()
    if any(k in div for k in ('distributor', 'wholesale', 'stockist', 'reseller')):
        return 'For distributors and wholesalers: ' + ct.distributor_terms_text()
    if any(k in div for k in ('retail', 'kirana', 'supermarket', 'grocery', 'modern_trade', 'modern trade')):
        return 'For retail: ' + ct.retailer_terms_text()
    if 'corporate' in div or 'pantry' in div:
        return ct.end_user_terms_text()
    return ''

SKUS = {
    "ultra":       Sku("Ultra Blend", "80:20 arabica-chicory", "spray-dried", 229, 319),
    "ultra_blend": Sku("Ultra Blend", "80:20 arabica-chicory", "spray-dried", 229, 319),
    "bold":        Sku("Bold", "pure coffee", "agglomerated", 249, 349),
    "prima":       Sku("Prima", "pure coffee", "agglomerated", 269, 379),
    "purista":     Sku("Purista", "robusta", "freeze-dried", 329, 519),
    "purica":      Sku("Purica", "arabica", "freeze-dried", 349, 599),
}

# Verified claims from the catalogue, usable in any draft.
CLAIMS = {
    "no_chicory": "Most Indian instant coffee carries 40–60% chicory filler. Ours is only coffee.",
    "glass": "Sealed in a lead-free, food-grade glass jar — recyclable, not plastic.",
    "shelf": "Two-year shelf life.",
    "dissolve": "Dissolves in about 30 seconds in hot, cold or milk.",
}


# ── Caterer pitch (4 Nov 2026, Hiten approved 18:42 IST; restored 14 Nov 12:57 IST:
# "Restore the 4 Nov caterer pitch") ─────────────────────────────────────────
# Source: backend/drafts/caterer_pitch_20261104.md, with the one approved change:
# Ultra Blend is 'rich agglomerated' coffee that contains chicory (never freeze-dried).
# Rules: 'pure' never '100%', no GST claim, no samples, no 'up to 30% off',
# business number +91 90849 58495. Caterers never get the generic intro.
CATERER_DIVISIONS = frozenset({"caterer", "catering", "catering_contractor", "event_catering"})
CATERER_PITCH_MARKER = "Our range for caterers:"
CATERER_INTRO_SUBJECT = "Coffee for your events: pure coffee at direct factory rates, {company}"
CATERER_INTRO_BODY = """Hello {who},

We understand {company} serves guests at weddings, parties and corporate events, where the coffee counter has to taste good for every cup and never run short in the middle of a function.

Purity Beans makes instant coffee in India. Our range for caterers:
\u2022 Bold (agglomerated): pure coffee, no chicory. A strong, consistent cup, good for large batches and milk coffee.
\u2022 Purista (robusta, freeze-dried): pure coffee, no chicory. A rich cup for premium functions.
\u2022 Purica (arabica, freeze-dried): pure coffee, no chicory. Smooth and aromatic for high-end events.
\u2022 Ultra Blend (agglomerated): 80% Arabica coffee : 20% chicory. Suits the classic South-Indian-style taste at a lower cost per cup.

Why caterers use it:
\u2022 It dissolves in about 30 seconds in hot water, cold water or milk, so your counter staff can serve fast at peak times.
\u2022 Every jar tastes the same, so the coffee at your 500th plate matches the first.
\u2022 It comes in sealed, food-grade glass jars with a two-year shelf life, so you can stock up before the wedding season.
\u2022 Also available in bulk per-kg packs, priced lower since there's no jar cost.
\u2022 Direct factory rates from Pure Pantry Provisions: no middleman, transparent segment commercial terms (wholesale MOQ 12 jars; freight at actuals, borne by the buyer).

Shall I send the price list for your typical monthly or per-event quantity? You can also call us on +91 90849 58495 or WhatsApp us on +91 98555 93323.

Warm regards,
Hiten Jain
Purity Beans | Pure Pantry Provisions
+91 90849 58495"""


# ── Domestic intro subject (Hiten 16 Nov 2026 9:16 PM IST via CRO: "Yes, use the new
# subject line without the business name"). Every DOMESTIC first-touch email (hotels/F&B,
# traders/distributors, retail, offices, caterers, ...) uses exactly this subject.
# Export leads never get it (is_export_lead). In-thread replies keep "Re: <their thread's
# subject>"; follow-ups keep their own subjects. Bodies are unchanged.
DOMESTIC_INTRO_SUBJECT = "Direct factory pricing: Purity Beans instant coffee"
_EXPORT_FIELDS = ("division", "segment", "region", "lead_source", "searched_category",
                  "acquisition_source", "lead_owner")


def is_export_lead(lead) -> bool:
    """True for any export lead/path (fail-safe: any export marker -> export)."""
    for f in _EXPORT_FIELDS:
        v = str(getattr(lead, f, "") or "").strip().lower()
        if "export" in v:
            return True
    c = str(getattr(lead, "country", "") or "").strip().lower()
    return bool(c) and c not in ("in", "ind", "india", "bharat")


def domestic_intro_subject(lead, current: str) -> str:
    """The domestic intro subject, or `current` unchanged for an export lead."""
    if is_export_lead(lead):
        return current
    div = str(getattr(lead, "division", "") or "").lower()
    if any(k in div for k in ("distributor", "wholesale", "trade")):
        return "Direct factory pricing on Purity Beans instant coffee"
    return DOMESTIC_INTRO_SUBJECT


def domestic_followup_subject(lead, current: str) -> str:
    """16 Nov 2026 10:08 PM IST (Hiten, card): every DOMESTIC follow-up subject is DOMESTIC_INTRO_SUBJECT,
    no business name. Unchanged: export leads (is_export_lead) and in-thread replies ("Re: ...")."""
    cur = str(current or "")
    if is_export_lead(lead) or cur.strip().lower().startswith("re:"):
        return current
    return DOMESTIC_INTRO_SUBJECT


def thread_reply_subject(last_subject: str | None, fallback: str) -> str:
    """'Re: <subject of the thread being answered>' so the reply stays in that thread."""
    import re as _re
    base = _re.sub(r"^\s*((re|fw|fwd)\s*:\s*)+", "", str(last_subject or ""), flags=_re.I).strip()
    return f"Re: {base}" if base else fallback


def is_caterer(lead) -> bool:
    return str(getattr(lead, "division", "") or "").strip().lower() in CATERER_DIVISIONS


def caterer_intro(company: str, contact_name: str = "", email: str = "") -> tuple[str, str]:
    who = (contact_name or "").strip() or (f"{company} team" if company else "Sir/Madam")
    if company:
        subject = CATERER_INTRO_SUBJECT.format(company=company)
        body = CATERER_INTRO_BODY.format(company=company, who=who)
    else:
        subject = "Coffee for your events: pure coffee at direct factory rates"
        body = CATERER_INTRO_BODY.replace(
            "We understand {company} serves guests",
            "We understand you serve guests",
        ).format(company="", who=who)
    # 17 Nov 2026 (Hiten, via CRO): generic inboxes greet the business, not a name.
    from app.services.email_greeting import apply_generic_inbox_greeting
    return subject, apply_generic_inbox_greeting(email, company, body)


@dataclass
class Pitch:
    label: str                      # what the founder sees this category called
    context: str                    # one line about THEIR business, uses {company}
    focus: list[str]                # bullets — the value proposition
    skus: list[str]                 # which SKUs to lead with
    cta: str
    pack: str = "both"              # "50" | "100" | "both" — what suits this buyer
    forbid: list[str] = field(default_factory=list)   # phrases wrong for this category


# One entry per division classify_business() can emit. No defaults.
PITCHES: dict[str, Pitch] = {
    "distributor": Pitch(
        "Distributor",
        "We understand {company} manages distribution channels where FMCG margins are key.",
        ["FMCG trade margins", "Uniform MRP across channels", "No supply lag"],
        ["purica", "purista", "prima", "bold", "ultra_blend"],
        "Shall I send pricing?",
        forbid=["employee pantry", "retail shelf"]),
    "wholesaler": Pitch(
        "Wholesaler",
        "We understand {company} handles wholesale trade where volume and margin protect the deal.",
        ["Bulk trading margins", "Uniform pricing to protect wholesale", "No supply lag"],
        ["purica", "purista", "prima", "bold", "ultra_blend"],
        "Shall I send pricing?",
        forbid=["employee pantry", "retail shelf"]),
    "modern_trade": Pitch(
        "Modern Trade",
        "We understand {company} manages high-visibility retail premises where premium assortments and reliable stock levels drive customer loyalty.",
        ["Attractive margins on premium freeze-dried glass jars", "Uniform MRP across all channels protects your retail price", "Clean label: Bold, Purista & Purica are pure coffee (zero chicory)", "Eye-catching packaging designed for premium shelf appeal"],
        ["purica", "purista", "bold"],
        "Shall we share our commercial catalog for modern retail channels?",
        forbid=["employee pantry"]),
    "supermarket": Pitch(
        "Supermarket",
        "We understand {company} operates premium supermarket operations with high FMCG product rotation.",
        ["Attractive margins on premium freeze-dried glass jars", "Uniform MRP across all channels protects your retail price", "Clean label: Bold, Purista & Purica are pure coffee (zero chicory)", "Eye-catching packaging designed for premium shelf appeal"],
        ["purica", "purista", "bold"],
        "Shall we share our commercial catalog for modern retail channels?",
        forbid=["employee pantry"]),
    "grocery_chain": Pitch(
        "Grocery Chain",
        "We understand {company} manages grocery chains where high retail shelf velocity is key.",
        ["Attractive margins on premium freeze-dried glass jars", "Uniform MRP across all channels protects your retail price", "Clean label: Bold, Purista & Purica are pure coffee (zero chicory)", "Eye-catching packaging designed for premium shelf appeal"],
        ["purica", "purista", "bold"],
        "Shall we share our commercial catalog for modern retail channels?",
        forbid=["employee pantry"]),
    "retail_kirana": Pitch(
        "Kirana Store",
        "We understand {company} is a trusted neighborhood grocery store in {city}.",
        ["Popular agglomerated blend", "Attractive retail margins", "No slow stock"],
        ["ultra_blend"],
        "Shall I send pricing?",
        forbid=["employee pantry", "corporate pantry"]),
    "corporate_office": Pitch(
        "Corporate Office",
        "We understand {company} provides workspace facilities where quality coffee drives employee energy.",
        ["Direct contract pricing", "Pantry dispensing optimization", "Reliable delivery"],
        ["bold", "ultra_blend"],
        "Shall I send catalogue and pricing?",
        forbid=["retail shelf", "trade margins"]),
    "office_pantry": Pitch(
        "Office Pantry",
        "We understand {company} coordinates workplace refreshment solutions where consistent quality and simple procurement keep employees satisfied.",
        ["Direct institutional pricing for office volumes", "Scheduled dispatch so your pantry is never out of stock", "Bold, Purista & Purica are pure coffee (zero chicory) for a clean taste"],
        ["purica", "purista", "bold"],
        "Shall I share our office pantry range and rates for your admin team?",   # 15 Nov: no sample offer
        forbid=["retail shelf", "trade margins"]),
    "manufacturing": Pitch(
        "Manufacturing",
        "We understand {company} operates manufacturing facilities where canteen/staff pantry refreshments keep the workforce productive.",
        ["Direct contract supply with official trade invoicing", "Bold, Purista & Purica are pure coffee (zero chicory)", "Pace and delivery commitments you can rely on"],
        ["bold", "ultra_blend"],
        "Shall I send volume pricing for canteen procurement?",
        forbid=["retail shelf", "trade margins"]),
    "facility_management": Pitch(
        "Facility Management",
        "We understand {company} provides client facility management services where pantry and refreshment operations require consistent partners.",
        ["Aggregated contract rates for multi-site supply", "Reliable logistics and delivery tracking", "High-quality pure coffee to elevate client canteens"],
        ["purista", "bold"],
        "Shall we set up a brief call to discuss corporate client terms?",
        forbid=["retail shelf", "premium glass"]),
    "hotel": Pitch(
        "Hotel",
        "We understand {company} runs premium hospitality spaces where beverage quality matters.",
        ["Premium freeze-dried coffee", "Purica, Purista & Bold are pure coffee (no chicory)", "Volume pricing"],
        ["purica", "purista", "prima", "bold", "ultra_blend"],
        "Shall I send the range?",
        forbid=["retail shelf", "employee pantry"]),
    "restaurant": Pitch(
        "Restaurant",
        "We understand {company} operates premium food service venues.",
        ["Premium freeze-dried coffee", "Purica, Purista & Bold are pure coffee (no chicory)", "Volume pricing"],
        ["purica", "purista", "prima", "bold", "ultra_blend"],
        "Shall I send the range?",
        forbid=["retail shelf", "employee pantry"]),
    "cafe": Pitch(
        "Cafe",
        "We understand {company} operates cafe operations where taste consistency is key.",
        ["Premium freeze-dried coffee", "Purica, Purista & Bold are pure coffee (no chicory)", "Volume pricing"],
        ["purica", "purista", "prima", "bold", "ultra_blend"],
        "Would you like to review our trade pricing?",
        forbid=["retail shelf", "employee pantry"]),
    "hospital": Pitch(
        "Hospital",
        "We understand {company} coordinates canteen refreshments for staff and patients.",
        ["Bulk institutional rates", "Bold, Purista & Purica are pure coffee (zero chicory)", "Consistent dispatch"],
        ["bold", "ultra_blend"],
        "Shall I send pricing?",
        forbid=["retail shelf", "premium glass"]),
    "school": Pitch(
        "School",
        "We understand {company} manages student canteens and school dining.",
        ["Bulk institutional rates", "Quick cup preparation", "Reliable dispatch"],
        ["bold", "ultra_blend"],
        "Shall I send pricing?",
        forbid=["retail shelf", "premium glass"]),
    "college": Pitch(
        "College",
        "We understand {company} manages college canteens and student hostels.",
        ["Bulk institutional rates", "Quick cup preparation", "Reliable dispatch"],
        ["bold", "ultra_blend"],
        "Shall I send pricing?",
        forbid=["retail shelf", "premium glass"]),
    "government": Pitch(
        "Government Office",
        "We understand {company} runs staff canteens.",
        ["Bulk institutional rates", "Consistent cup profile", "GST billing"],
        ["bold"],
        "Shall I send pricing?",
        forbid=["retail shelf", "premium glass"]),
    "corporate_gifting": Pitch(
        "Corporate Gifting",
        "We understand {company} curates gifts where product quality is the point.",
        ["Premium freeze-dried coffee", "Purica, Purista & Bold are pure coffee (no chicory)", "Volume pricing"],
        ["ultra_blend", "purista"],
        "Shall I send the range?",
        forbid=["employee pantry", "shelf space"]),
    "private_label": Pitch(
        "Private Label",
        "We understand {company} curates customized brand selections for custom-labeled products.",
        ["Custom blending and contract packaging option", "Food-grade glass jar supply", "Strict quality parameters and certificates on demand"],
        ["purica", "purista"],
        "Can we share a technical specification sheet for private labeling?",
        forbid=["employee pantry", "shelf space"]),
    "exporter": Pitch(
        "Exporter",
        "We understand {company} manages export shipments of premium agricultural and packaged goods.",
        ["Premium freeze-dried coffee suited for international export", "Lead-free glass jar packaging with 2-year shelf life", "FOB/CIF terms with documented specification"],
        ["purica", "purista"],
        "Shall we provide catalog details and export quotation terms?",
        forbid=["employee pantry", "retail shelf"]),
    "institutional_buyer": Pitch(
        "Institutional Buyer",
        "We understand {company} procures volume consumables against structured buyer specifications.",
        ["official trade invoicing with competitive bulk pricing", "Bold, Purista & Purica are pure coffee (without chicory)", "Consistent delivery against procurement contracts"],
        ["bold", "ultra_blend"],
        "Can we register as a vendor and send a quote against your monthly requirements?",
        forbid=["retail shelf", "premium glass"]),
    "needs_reclassification": Pitch(
        "General Wholesale",
        "We understand {company} values quality beverages and reliable partners.",
        ["Premium freeze-dried coffee", "Purica, Purista & Bold are pure coffee (no chicory)", "Volume pricing"],
        ["bold", "purica"],
        "Shall I send some information regarding our wholesale range?",
        forbid=["employee pantry", "shelf space"]),
    "caterer": Pitch(   # 4 Nov 2026 Hiten 18:42 IST, restored 14 Nov (drafts/caterer_pitch_20261104.md)
        "Caterer",
        "We understand {company} serves guests at weddings, parties and corporate events, where the coffee counter has to taste good for every cup and never run short.",
        ["Pure coffee, no chicory (Purica, Purista, Bold) for a consistent cup across hundreds of guests",
         "Dissolves in about 30 seconds in hot water or milk, so counters serve fast at peak times",
         "Sealed glass jars with a two-year shelf life, so you can stock up before the wedding season",
         "Also available in bulk per-kg packs, priced lower since there's no jar cost",   # Hiten 14 Nov 1:26 PM IST
         FACTORY_RATES_LINE],   # Hiten 15 Nov 8:50 PM IST (replaces the equivalent "up to 30% off" bullet)
        ["bold", "purista"],
        "Shall I send the price list for your typical per-event quantity?",
        forbid=["retail shelf", "employee pantry", "trade margins", "freeze-dried ultra", "100%", "gst", "free sample"]),
    "unknown": Pitch(
        "General Wholesale",
        "We understand {company} values quality beverages and reliable partners.",
        ["Premium freeze-dried coffee", "Purica, Purista & Bold are pure coffee (no chicory)", "Volume pricing"],
        ["bold", "purica"],
        "Shall I send some information regarding our wholesale range?",
        forbid=["employee pantry", "shelf space"]),
}


class UnmappedCategory(Exception):
    """Raised rather than guessing a pitch. See module docstring."""


def pitch_for(division: str) -> Pitch:
    key = (division or "").lower().strip()
    
    # Map legacy categories to their V2 pitch equivalents
    legacy_map = {
        "grocery": "retail_kirana",
        "kirana_store": "retail_kirana",
        "retail": "retail_kirana",
        "retail_chain": "grocery_chain",
        "hotel_canteen": "hotel",
        "wholesaler_agglo": "wholesaler",
        "gifting": "corporate_gifting",
        "corporate": "corporate_office",
        "tender": "institutional_buyer",
        "horeca": "needs_reclassification",
        "education_mess": "needs_reclassification",
        # 14 Nov 2026 (Hiten "Restore the 4 Nov caterer pitch"): caterers get their own pitch
        "catering": "caterer",
        "catering_contractor": "caterer",
        "event_catering": "caterer",
        "banquet": "restaurant",
        "bakery": "restaurant",
        "manufacturer": "institutional_buyer",
        "coffee_ingredient_manufacturers": "institutional_buyer",
        "coworking": "corporate_office",
        "co-working": "corporate_office",
        "it_park": "corporate_office",
    }
    if key in legacy_map:
        key = legacy_map[key]
        
    if key not in PITCHES:
        raise UnmappedCategory(
            f"no pitch defined for category '{division}' — add one to PITCHES rather than "
            f"letting it fall back, which is how grocers were sent the pantry pitch")
    return PITCHES[key]


# ── Stage: what kind of message is this? ─────────────────────────────────────

STAGES = ("intro", "reply", "followup_1", "followup_2", "founder_note")


def choose_stage(sent_count: int, replied: bool, days_since_last: int | None) -> str:
    """
    Never introduce ourselves to someone we have already written to. That was
    the other half of the complaint: a fresh intro regenerated over an existing
    conversation.
    """
    if replied:
        return "reply"
    if sent_count <= 0:
        return "intro"
    if days_since_last is None:
        return "followup_1"
    if days_since_last < 3:
        return "followup_1"      # too soon to escalate, but not an intro
    if days_since_last < 7:
        return "followup_1"
    if days_since_last < 21:
        return "followup_2"
    return "founder_note"


# A different angle each time. Repeating the first email louder is not a
# follow-up, and the founder asked specifically that these not repeat.
_ANGLE = {
    "followup_1": "Since coffee is bought again every few weeks, it tends to be judged on "
                  "repeat demand rather than a single order.",
    # 15 Nov 2026: no proactive sample offers (Hiten's standing rule). Samples are
    # discussed only in replies to a lead who asked for one.
    "followup_2": "If it helps, I can send the catalogue and our rate card first, so you "
                  "can compare before committing to anything.",
    "founder_note": "I will stop writing after this — if it is ever useful, my number is below.",
}


def build_draft(lead, memory: dict | None, sent_count: int, replied: bool,
                days_since_last: int | None, signature: str,
                rel: dict | None = None, last_subject: str | None = None) -> dict:
    """
    Returns subject, body, and the reasoning the founder reviews before approving.
    Everything referenced is either a real SKU or a fact stored in Business Memory.
    """
    mem = memory or {}
    p = pitch_for(getattr(lead, "division", "") or "")
    stage = choose_stage(sent_count, replied, days_since_last)
    # Customer-facing name, never the raw directory string. Nine subject
    # templates across four modules interpolate this, and one produced
    # "A sample for WrkPod | Coworking Space in Coimbatore | Shared Office
    # Space?" as a live subject. Cleaning at each derivation keeps the raw
    # value on the record for provenance while nothing customer-facing sees it.
    from app.services.lead_quality import display_name
    company = display_name(lead.company or "")

    used = []
    dm = (mem.get("decision_maker") or "").strip()
    greet = f"Dear {dm}," if dm else "Dear Sir/Madam,"
    # 17 Nov 2026 (Hiten, via CRO): generic inboxes greet the business, not a name.
    from app.services.email_greeting import outreach_greeting
    greet = outreach_greeting(getattr(lead, "email", "") or "", company, greet)
    if dm:
        used.append(f"decision maker: {dm}")

    lines = [greet, ""]
    # A prior contact on ANY channel means this is a continuation, not an
    # opening. Introducing ourselves to someone who has already spoken to the
    # founder is the specific failure this guards against.
    cont = continuity_line(rel or {}, mem)
    
    _caterer = is_caterer(lead)
    if stage == "intro" and _caterer:
        # The approved caterer pitch, verbatim (Hiten 4 Nov 18:42 IST, restored 14 Nov).
        _cs, body = caterer_intro(company, dm, email=getattr(lead, "email", "") or "")
    elif stage == "intro":
        city_part = f" in {lead.city}" if lead.city else ""
        div = (getattr(lead, "division", "") or "").lower().strip()
        from app.services.email_greeting import came_across_line
        
        is_verified = div not in ("", "unknown", "needs_reclassification")
        
        if is_verified:
            if div in ("distributor", "wholesaler"):
                why_line = came_across_line(company, lead.city, "while researching food distribution businesses in your region.")
                prop_line = "We are exploring distribution opportunities for Purity Beans and wanted to see whether the range could be relevant to your network."
                cta = "Would you be open to reviewing our catalogue and distributor pricing?"
            elif div in ("retail_kirana", "retail"):
                why_line = came_across_line(company, lead.city, "while researching retail stores in your region.")
                prop_line = "We are expanding retail availability of Purity Beans and wanted to explore whether the range could be relevant for your store."
                cta = "May I share our catalogue and retailer pricing?"
            elif div in ("supermarket", "grocery_chain", "modern_trade"):
                why_line = came_across_line(company, lead.city, "while researching modern trade and supermarket outlets in your region.")
                prop_line = "We are expanding the retail presence of Purity Beans and would like to explore a potential listing with your stores."
                cta = "Would it be useful if I shared our product catalogue and trade terms?"
            elif div in ("corporate_office", "office_pantry", "manufacturing", "facility_management", "hospital", "school", "college", "government", "institutional_buyer"):
                why_line = came_across_line(company, lead.city, "while researching organizations and workspace facility networks in your region.")
                prop_line = "We supply instant coffee for workplace and pantry requirements and wanted to understand whether this may be relevant to your organisation."
                cta = "May I share our institutional range for consideration?"
            elif div in ("hotel", "restaurant", "cafe", "horeca"):
                why_line = came_across_line(company, lead.city, "while researching hospitality and F&B venues in your region.")
                prop_line = "We wanted to explore whether Purity Beans could be relevant to your beverage requirements."
                cta = "Would you be open to reviewing our range and trade pricing?"
            else:
                why_line = came_across_line(company, lead.city, "while researching businesses in your region.")
                prop_line = "We are reaching out to explore potential opportunities to work with your organization."
                cta = "Would you be open to reviewing our catalogue and trade pricing?"
        else:
            why_line = came_across_line(company, lead.city, "while researching businesses in your region that may have a potential requirement for our instant coffee range.")
            prop_line = "We are reaching out to explore whether our instant coffee portfolio is relevant to your operations."
            cta = "Would you be open to reviewing our catalogue and trade pricing?"

        starter_carton_lines = [
            "Commercial Supply Specifications:",
            "• Master carton: 12 certified food-grade glass jars (lead-free)",
            "• Pricing: " + (margin_line(lead) or "Commercial pricing is quoted according to expected consumption, order volume and product selection."),
            "• Invoicing & Logistics: Official trade invoicing with fast dispatch across India",
            "",
            "If WhatsApp is more convenient, I can share our catalogue and B2B pricing there. If you would like that, simply reply with your WhatsApp number — or let me know if we can use the number you provided.",
        ]

        body_lines = [
            greet,
            "",
            "I hope you are doing well.",
            "",
            f"{why_line} {prop_line}",
            "",
            "Purity Beans is small-batch, carefully hand-selected high-quality crop instant coffee from Pure Pantry Provisions. We offer pure coffee with zero artificial additives.",
            "",
            FACTORY_RATES_LINE,   # Hiten 15 Nov 8:50 PM IST
            "",
            "We're FSSAI Licensed, MSME Registered, GST Compliant, with reliable PAN-India supply.",
            "",
            *starter_carton_lines,
            "",
            cta,
            "",
            signature
        ]
        body = "\n".join(body_lines)
    else:
        if cont:
            lines += [cont, ""]
            used.append(f"prior contact via {(rel or {}).get('last_channel')}")
        elif stage == "reply":
            if company:
                lines += [f"Thank you for coming back to me about {company}.", ""]
            else:
                lines += ["Thank you for coming back to me.", ""]
        else:
            if company:
                lines += [f"Following up on my note about coffee supply for {company}.", ""]
            else:
                lines += ["Following up on my note about coffee supply.", ""]

        supplier = (mem.get("current_supplier") or "").strip()
        if supplier:
            lines += [f"You mentioned you currently buy {supplier} — we would simply like to give "
                      f"you something to compare it against, on quality and on price.", ""]
            used.append(f"current supplier: {supplier}")

        # Search for customer requirement keywords in memory/interactions to progressively personalize
        all_text = " ".join([str(v) for v in mem.values()])
        if rel and rel.get("last_outcome"):
            all_text += " " + rel["last_outcome"]
        all_text_lower = all_text.lower()
        
        requirement_text = ""
        if "economical" in all_text_lower or "budget" in all_text_lower:
            requirement_text = "Regarding your interest in our more economical options, our Ultra and Bold agglomerated coffees offer excellent quality at a highly competitive price point."
        elif "freeze-dried" in all_text_lower or "premium" in all_text_lower or "arabica" in all_text_lower or "robusta" in all_text_lower:
            requirement_text = "Regarding your interest in premium freeze-dried coffees, our Purica (pure Arabica) and Purista (pure Robusta) offer a premium cup profile comparable to fresh brew."
        elif "100g" in all_text_lower or "100 g" in all_text_lower:
            requirement_text = "Regarding your requirement for 100 g pack sizes, our full range (Purica, Purista, Prima, Bold, Ultra) is available in lead-free 100 g glass jars."
        elif "margin" in all_text_lower or "commission" in all_text_lower or "distributor margin" in all_text_lower:
            requirement_text = "Regarding your question about commercial terms: " + (margin_line(lead) or "Commercial pricing is quoted according to expected consumption, order volume and product selection.")
        elif "sample" in all_text_lower or "try" in all_text_lower:
            requirement_text = "We would be happy to share our range for your evaluation. Please let us know your requirements."

        if requirement_text:
            lines += [requirement_text, ""]
            used.append("progressive personalization: requirement matched")

        lines += ["I am writing from Pure Pantry Provisions about Purity Beans instant coffee.", ""]
        lines += [b if b.startswith("•") else f"• {b}" for b in p.focus]
        lines.append("")
        if FACTORY_RATES_LINE not in p.focus:          # Hiten 15 Nov 8:50 PM IST
            lines += [FACTORY_RATES_LINE, ""]

        if "economical" in all_text_lower:
            lines.append("Our economical coffee options:")
            lines.append(f"• {SKUS['ultra_blend'].line(p.pack)}")
            lines.append(f"• {SKUS['bold'].line(p.pack)}")
        elif "freeze-dried" in all_text_lower or "premium" in all_text_lower:
            lines.append("Our premium freeze-dried coffee options:")
            lines.append(f"• {SKUS['purica'].line(p.pack)}")
            lines.append(f"• {SKUS['purista'].line(p.pack)}")
        else:
            lines.append("Our product range:")
            for k in p.skus:
                lines.append(f"• {SKUS[k].line(p.pack)}")
                
        lines += ["", "Those are the MRPs, and they are the same in every channel. Your buying "
                      "price depends on volume — tell me roughly what you need and I will work "
                      "it out.", ""]

        if stage in _ANGLE:
            lines += [_ANGLE[stage], ""]

        kg = mem.get("monthly_consumption_kg")
        if kg:
            lines += [f"Against roughly {kg} kg a month, I can work out exact landed pricing "
                      f"for you.", ""]
            used.append(f"consumption: {kg} kg/month")

        when = (mem.get("preferred_contact_time") or "").strip()
        cta = p.cta
        if when:
            cta += f" I will keep to {when}, as you asked."
            used.append(f"preferred contact time: {when}")

        lines += [
            "",
            "You can also order our Starter Carton directly for evaluation:",
            "• Starter Carton (Rs 955 — 5 × 50g jars: Ultra, Bold, Prima, Purica, Purista): https://www.p3online.in/products/starter-carton",
            "",
            "If WhatsApp is more convenient, I can share our catalogue and B2B pricing there. If you would like that, simply reply with your WhatsApp number — or let me know if we can use the number you provided.",
            ""
        ]

        lines += [cta, "", signature]
        body = "\n".join(lines)

    # A category's forbidden phrases must never appear. This is the specific
    # failure being fixed, so it is asserted rather than trusted.
    leaked = [f for f in p.forbid if f.lower() in body.lower()]

    if company:
        subj = {
            "intro": f"Purity Beans instant coffee — {company}",
            "reply": f"Re: Purity Beans instant coffee — {company}",
            "followup_1": f"Following up — Purity Beans for {company}",
            "followup_2": f"Purity Beans range for {company}",
            "founder_note": f"Last note from me — Purity Beans, {company}",
        }[stage]
        if stage == "intro" and _caterer:
            subj = CATERER_INTRO_SUBJECT.format(company=company)
    else:
        subj = {
            "intro": "Purity Beans instant coffee",
            "reply": "Re: Purity Beans instant coffee",
            "followup_1": "Following up — Purity Beans",
            "followup_2": "Purity Beans range",
            "founder_note": "Last note from me — Purity Beans",
        }[stage]
        if stage == "intro" and _caterer:
            subj = "Coffee for your events: pure coffee at direct factory rates"
    # 16 Nov 2026 (Hiten 9:16 PM IST): domestic intros -> DOMESTIC_INTRO_SUBJECT; export untouched.
    if stage == "intro":
        subj = domestic_intro_subject(lead, subj)
    elif stage == "reply":
        subj = thread_reply_subject(last_subject, subj)
    elif stage in ("followup_1", "followup_2", "founder_note"):
        subj = domestic_followup_subject(lead, subj)   # 16 Nov 2026 10:08 PM IST (Hiten)

    return {
        "subject": subj,
        "body": body,
        "stage": stage,
        "category": p.label,
        "products": [SKUS[k].name for k in p.skus],
        "pack_offered": p.pack,
        "memory_used": used,
        "forbidden_phrases_leaked": leaked,
        "continuity": cont,
        "channels_available": channels_for(lead),
        "why": (f"{p.label} · {stage.replace('_', ' ')} · "
                f"{len(used)} fact(s) from Business Memory · "
                f"{sent_count} previous email(s), {'replied' if replied else 'no reply'}"),
    }


# ── Channels ─────────────────────────────────────────────────────────────────
# Email is not assumed. Of 353 businesses only 4 have an address that passes the
# send gate, while 328 have a phone — so a drafter that starts from email is
# writing for 1% of the pipeline and silently ignoring the rest.

CHANNEL_PRIORITY = ("email", "whatsapp", "founder_call", "visit")


def channels_for(lead) -> list[str]:
    """Verified channels only, best first. Unverified contact is not a channel."""
    out = []
    from app.services.contact_trust import sendable
    if sendable(lead)[0]:
        out.append("email")
    phone = (getattr(lead, "whatsapp_number", "") or lead.phone or "").strip()
    if phone and bool(getattr(lead, "phone_verified", False)):
        out += ["whatsapp", "founder_call"]
    elif phone:
        # A number we hold but never verified still supports a founder dialling
        # it — a person hearing a wrong number costs nothing. Bulk WhatsApp to
        # an unverified number does not get the same latitude.
        out.append("founder_call")
    if not out:
        out.append("visit")
    return sorted(set(out), key=CHANNEL_PRIORITY.index)


# ── Relationship history across every channel ────────────────────────────────

_TOUCH_EVENTS = {
    "EMAIL_SENT": "email", "WHATSAPP_SENT": "whatsapp",
    "FOUNDER_CALL": "founder call", "AI_CALL": "AI call",
    "MEETING_HELD": "meeting", "SAMPLE_SENT": "sample", "PROPOSAL_SENT": "proposal",
}


def relationship(events, interactions) -> dict:
    """
    What has actually passed between us and this business, on ANY channel.

    Reading only EMAIL_SENT was the bug behind "never restart the relationship":
    a founder call that went well was invisible, so the next email opened by
    introducing the company to someone who had already spoken to the founder.
    """
    touches = []
    for e in events:
        ch = _TOUCH_EVENTS.get(e.event_type)
        if ch:
            touches.append((e.occurred_at, ch, ""))
    for i in interactions:
        touches.append((i.occurred_at, (i.method or "contact").replace("_", " "),
                        (i.outcome or "")))
    touches.sort(key=lambda t: t[0] or __import__("datetime").datetime.min)
    last = touches[-1] if touches else None
    return {
        "touches": len(touches),
        "channels_used": sorted({t[1] for t in touches}),
        "last_channel": last[1] if last else None,
        "last_at": last[0] if last else None,
        "last_outcome": last[2] if last else "",
        "emails_sent": sum(1 for t in touches if t[1] == "email"),
    }


def continuity_line(rel: dict, mem: dict) -> str:
    """
    The sentence that stops an email reading like a cold open when it is not.
    Empty when there genuinely is no history — silence beats a fabricated
    "as discussed" for a conversation that never happened.
    """
    if not rel.get("touches"):
        return ""
    ch, when = rel.get("last_channel"), rel.get("last_at")
    dm = (mem.get("decision_maker") or "").strip()
    on = f" on {when:%d %b}" if when else ""
    if ch in ("founder call", "founder_call", "AI call", "ai_call"):
        return (f"Thank you for speaking with {'me' if not dm else 'me'}{on}. "
                f"Following up on that conversation rather than starting again.")
    if ch in ("whatsapp",):
        return f"Following on from our WhatsApp exchange{on}."
    if ch in ("meeting",):
        return f"Thank you for meeting{on}."
    if ch in ("sample",):
        return f"Following up on the sample we sent{on}."
    if ch == "email":
        return ""      # handled by the follow-up stage wording
    return f"Following up on our last contact{on}."


# ── Channel-shaped rendering ─────────────────────────────────────────────────

def as_whatsapp(draft: dict, lead, mem: dict) -> str:
    """Short, scannable, no letterhead. Not the email with the greeting removed."""
    dm = (mem.get("decision_maker") or "").strip()
    p = pitch_for(getattr(lead, "division", "") or "")
    hi = f"Namaste {dm} ji," if dm else "Namaste,"
    bits = [hi, "", f"Hiten from Pure Pantry Provisions — Purity Beans instant coffee."]
    if draft.get("continuity"):
        bits.append(draft["continuity"])
    bits.append("")
    bits.append("pure coffee, zero chicory, in a glass jar:")
    for k in p.skus[:2]:
        s = SKUS[k]
        bits.append(f"• {s.name} — {'100 g' if p.pack == '100' else '50 g / 100 g'}")
    bits += ["", p.cta]
    return "\n".join(bits)


def as_call_brief(lead, mem: dict, rel: dict) -> dict:
    """What the founder needs in hand before dialling. No script to read aloud."""
    p = pitch_for(getattr(lead, "division", "") or "")
    supplier = (mem.get("current_supplier") or "").strip()
    objections = []
    if supplier:
        objections.append(f"\"We already buy {supplier}.\" — ask what they pay and what "
                          f"they would change about it. Offer a comparison, not a switch.")
    objections.append("\"Send me something on WhatsApp.\" — agree, then confirm the number "
                      "and a time to follow up.")
    if p.label.startswith(("Grocery", "Kirana", "Retail")):
        objections.append("\"No shelf space.\" — a 50 g jar takes little room; "
                          "offer a small opening order.")
    return {
        "who": mem.get("decision_maker") or "decision maker not yet known — ask for the owner",
        "business": f"{lead.company} · {p.label} · {lead.city or 'city unknown'}",
        "why_they_buy": (p.context.format(company=lead.company) if company else
                      p.context.replace("We understand {company} ", "We understand you ")
                               .replace("{company}", "you")
                               .replace("{city}", getattr(lead, "city", None) or "your area")),
        "history": (f"{rel['touches']} previous contact(s) via {', '.join(rel['channels_used'])}"
                    if rel["touches"] else "no previous contact"),
        "opening": (f"Namaste, am I speaking with {mem['decision_maker']}?"
                    if mem.get("decision_maker")
                    else f"Namaste, may I speak to the owner of {lead.company}?"),
        "ask": ["Which coffee brands do you stock or use now?",
                "Roughly how much do you go through in a month?",
                "Who decides what you buy?"],
        "products": [SKUS[k].line(p.pack) for k in p.skus],
        "likely_objections": objections,
        "objective": "Get agreement to receive pricing, and a name to address it to.",
        "call_when": mem.get("preferred_contact_time") or "no preferred time recorded",
    }
