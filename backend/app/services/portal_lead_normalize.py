"""Portal / lead-hunt lead normalisation (2 Dec 2026, Hiten t372u "fix remaining").

The 9 AM / 2 PM / 6 PM lead hunt inserted rows whose number sat only in
whatsapp_number (phone blank -> not dialable), with no geocode (ring 6) and a
free-text searched_category ("hotel (new, independent)") that maps to no
category_call_days.json day. Every future portal lead goes through
normalize_lead_fields() (scripts/ingest_portal_leads.py) so it is born:
  * phone        = canonical +91-XXXXXXXXXX (from phone, else whatsapp_number, else
                   the first number in the notes);
  * lat/long + distance_from_origin (territory.ORIGIN, haversine) from explicit
                   coordinates or the town table below (precision recorded);
  * searched_category = a canonical key that exists in config/category_call_days.json.
Pure functions, no DB, no network.
"""
from __future__ import annotations

import re

from app.services import territory

# Town centres (Nominatim / OSM, checked 2 Dec 2026). City-centroid precision.
TOWN_COORDS: dict[str, tuple[float, float]] = {
    "abohar": territory.ORIGIN,
    "malout": (30.1891, 74.4995),
    "sri muktsar sahib": (30.4762, 74.5161), "muktsar": (30.4762, 74.5161),
    "fazilka": (30.4028, 74.0283),
    "jalalabad": (30.6066, 74.2550),
    "bathinda": (30.2110, 74.9455),
    "barnala": (30.3745, 75.5486),
    "sirsa": (29.5336, 75.0177),
    "sri ganganagar": (29.9094, 73.8800), "ganganagar": (29.9094, 73.8800),
    "hanumangarh": (29.5815, 74.3294),
    "ferozepur": (30.9254, 74.6131), "firozpur": (30.9254, 74.6131),
    "faridkot": (30.6769, 74.7556),
    "kotkapura": (30.5833, 74.8333),
    "moga": (30.8165, 75.1717),
    "mandi dabwali": (29.9657, 74.7029), "dabwali": (29.9657, 74.7029),
    "budhlada": (29.9256, 75.5499),
    "mansa": (29.9995, 75.3937),
    "phillaur": (31.0183, 75.7839),
    "apra": (31.0856, 75.8784),
    "ludhiana": (30.9010, 75.8573),
    "jalandhar": (31.3260, 75.5762),
    "amritsar": (31.6340, 74.8723),
    "patiala": (30.3398, 76.3869),
    "chandigarh": (30.7333, 76.7794),
    "mohali": (30.7046, 76.7179),
    "delhi": (28.6139, 77.2090), "new delhi": (28.6139, 77.2090),
}

# Free text -> canonical category_call_days.json key. Earliest match in the text wins.
CATEGORY_SYNONYMS: tuple[tuple[str, str], ...] = (
    (r"guest\s*house|homestay|home\s*stay|\bpg\b", "guest_house"),
    (r"\bresorts?\b", "resort"),
    (r"\bhotels?\b|\bmotel\b|\blodge\b|\binn\b", "hotel"),
    (r"banquet|marriage\s+palace|wedding\s+venue|party\s+hall", "banquet"),
    (r"cater(?:er|ers|ing)", "caterer"),
    (r"caf[eé]s?\b|coffee\s*shop|dessert\s*bar|ice\s*cream|shake|cold\s*coffee", "cafe"),
    (r"cloud\s*kitchen|\bqsr\b|fast\s*food|restaurant|resto\b|bistro|food\s*court", "restaurant"),
    (r"\bdhaba\b", "dhaba"),
    (r"canteen|office\s*pantry|pantry", "institutional_buyer"),
    (r"bakery|bakers?\b|cake\s*shop", "bakery"),
    (r"super\s*stockist", "super_stockist"),
    (r"distribut(?:or|ors|ion)", "distributor"),
    (r"wholesal(?:e|er|ers)", "wholesaler"),
    (r"\bstockists?\b|cash\s*(?:&|and|n)\s*carry", "stockist"),
    (r"hyper\s*market", "hypermarket"),
    (r"super\s*mar(?:ket|t)|\bmart\b|departmental\s*store", "supermarket"),
    (r"kirana|grocery|provision\s*store|general\s*store", "grocery"),
    (r"corporate\s*gift|gift\s*hamper|hampers?|gifting", "corporate_gifting"),
    (r"export(?:er|ers)?\b", "exporter"),
    (r"import(?:er|ers)?\b", "importer"),
    (r"hospital", "hospital"),
    (r"clinic", "clinic"),
    (r"school", "school"),
    (r"college|university", "college"),
    (r"coaching|institute|academy", "coaching"),
    (r"corporate\s*office|\boffice\b|it\s*park", "corporate_office"),
)


def _config_keys() -> set[str]:
    try:
        from app.services import cold_retry_policy as crp
        cfg = crp.config()
        keys = set()
        for vals in (cfg.get("categories") or {}).values():
            keys |= {str(v).strip().lower() for v in (vals or [])}
        return keys
    except Exception:  # noqa: BLE001
        return set()


def canonical_category(raw: str | None, division: str | None = None) -> str | None:
    """Canonical category_call_days.json key for a free-text category, else None."""
    keys = _config_keys()
    for cand in (raw, division):
        c = (cand or "").strip().lower()
        if not c:
            continue
        direct = re.sub(r"[\s\-/]+", "_", c)
        if direct in keys:
            return direct
        text = re.sub(r"\([^)]*\)", " ", c)  # drop "(new, independent)" notes
        best = None
        for rx, key in CATEGORY_SYNONYMS:
            m = re.search(rx, text, re.I)
            if m and (not keys or key in keys) and (best is None or m.start() < best[0]):
                best = (m.start(), key)
        if best:
            return best[1]
    return None


_NUM_RE = re.compile(r"(?:\+?91[\s\-]*)?0?[6-9](?:[\s\-]*\d){9}")


def canonical_in_phone(raw: str | None) -> str | None:
    """First Indian mobile in the text as +91-XXXXXXXXXX, else None."""
    if not raw:
        return None
    m = _NUM_RE.search(str(raw))
    if not m:
        return None
    d = re.sub(r"\D", "", m.group(0))
    d = d[-10:]
    if len(d) != 10 or d[0] not in "6789":
        return None
    return "+91-" + d


def all_in_phones(raw: str | None) -> list[str]:
    out = []
    for m in _NUM_RE.finditer(str(raw or "")):
        p = canonical_in_phone(m.group(0))
        if p and p not in out:
            out.append(p)
    return out


def geocode(city: str | None, lat=None, lon=None) -> tuple[float | None, float | None, str]:
    """(lat, lon, precision). Explicit coordinates win; else the town table."""
    try:
        if lat not in (None, "", 0) and lon not in (None, "", 0):
            return float(lat), float(lon), "explicit"
    except (TypeError, ValueError):
        pass
    c = re.sub(r"\([^)]*\)", " ", (city or "").lower())
    c = re.sub(r"[^a-z ]+", " ", c)
    c = re.sub(r"\s+", " ", c).strip()
    if c in TOWN_COORDS:
        la, lo = TOWN_COORDS[c]
        return la, lo, "city_centroid"
    for name in sorted(TOWN_COORDS, key=len, reverse=True):
        if re.search(r"\b%s\b" % re.escape(name), c):
            la, lo = TOWN_COORDS[name]
            return la, lo, "city_centroid"
    return None, None, "unknown"


def distance_km(lat, lon) -> float | None:
    if lat is None or lon is None:
        return None
    return round(territory.haversine_km(territory.ORIGIN, (float(lat), float(lon))), 2)


def normalize_lead_fields(rec: dict) -> dict:
    """Return the normalised column values for one portal lead record.

    rec keys (any may be missing): phone, whatsapp_number, notes, city,
    latitude, longitude, searched_category, division.
    Raises ValueError when no dialable/whatsapp number or no canonical category
    can be found (the caller must then fix the record, never guess)."""
    phone = (canonical_in_phone(rec.get("phone"))
             or canonical_in_phone(rec.get("whatsapp_number"))
             or canonical_in_phone(rec.get("notes")))
    wa = canonical_in_phone(rec.get("whatsapp_number")) or phone
    la, lo, prec = geocode(rec.get("city"), rec.get("latitude"), rec.get("longitude"))
    cat = canonical_category(rec.get("searched_category"), rec.get("division"))
    if cat is None:
        raise ValueError("no canonical category for %r / %r" % (rec.get("searched_category"), rec.get("division")))
    out = {
        "phone": phone,
        "whatsapp_number": wa,
        "latitude": la,
        "longitude": lo,
        "distance_from_origin": distance_km(la, lo),
        "origin_city": territory.ORIGIN_CITY,
        "geocode_precision": prec,
        "searched_category": cat,
        "alt_phones": [p for p in all_in_phones(" ".join(str(rec.get(k) or "") for k in ("phone", "notes"))) if p != phone],
    }
    # division follows the canonical key when the record had none / free text
    div = (rec.get("division") or "").strip().lower()
    out["division"] = div if div and div in _config_keys() else cat
    return out
