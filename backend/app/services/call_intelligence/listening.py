"""Turn a finished call's transcript into durable, compounding lessons.

The agent already hears every call (STT) and the classifier already tags
outcomes and objections. This module adds the part that makes the loop
compound across calls:

  * what the customer asked for (price / MOQ / sample / catalogue / visit /
    GST bill) -- the strongest buying signal, and the thing the NEXT call
    should lead with for the same segment;
  * what was said before a hard refusal, so the next brief never repeats it;
  * short verbatim quotes as evidence, so a founder can audit a lesson
    without listening to the audio.

Advisory only. It never changes consent, DND, retry or callback policy and
never rewrites a prompt by itself: capture.finalize_call merges the result
into the CallResult row and the existing brief/lessons pipeline decides what
the next dial actually says.
"""
from __future__ import annotations

import re
from typing import Any

MAX_QUOTE = 90
MAX_WORKED = 6
MAX_FAILED = 4

# Signals that the conversation moved TOWARDS a sale. Ordered by strength:
# a request for rates or a sample outranks a polite acknowledgement.
_WORKED: dict[str, tuple[str, ...]] = {
    "ASKED_PRICE": (
        "rate kya", "rate batao", "rates batao", "price kya", "price batao",
        "kitne ka", "kitne mein", "daam", "rate list", "price list",
        "how much", "what rate", "per kg rate",
        "रेट", "कीमत", "दाम", "कितने का", "रेट क्या",
    ),
    "ASKED_SAMPLE": (
        "sample", "sample bhejo", "taste", "try kar", "trial",
        "सैंपल", "नमूना", "चख",
    ),
    "ASKED_CATALOGUE": (
        "catalogue", "catalog", "brochure", "details bhejo", "whatsapp",
        "email bhejo", "pdf", "कैटलॉग", "डिटेल", "जानकारी भेज",
    ),
    "ASKED_MOQ": (
        "moq", "minimum", "kitna minimum", "kitne piece", "kitne box",
        "minimum order", "carton", "मिनिमम", "कितना मिनिमम", "कितने पीस",
    ),
    "ASKED_VISIT": (
        "visit", "milne", "milte", "aa jao", "aake milo", "meeting",
        "office aao", "मिलने", "मिलते", "आ जाओ",
    ),
    "ASKED_TERMS": (
        "gst", "bill", "invoice", "credit", "udhaar", "payment terms",
        "जीएसटी", "बिल", "इनवॉइस", "उधार",
    ),
    "ACCEPTED": (
        "haan bhejo", "bhej do", "interested", "theek hai", "chalega",
        "ok bhejo", "send kar do", "haan theek",
        "हाँ भेजो", "हां भेजो", "ठीक है", "चलेगा", "भेज दो",
        # 3 Dec 2026 (Hiten t822u: "bheij deo -> this means opt in")
        "bheij deo", "bhej deo", "bhej dio", "bhej dijiye", "bhej dena", "kar do",
        "भेज दीजिए", "भेज देना", "भेज देओ", "ਭੇਜ ਦਿਓ", "ਭੇਜ ਦੋ", "ਭੇਜ ਦੇਣਾ",
    ),
}

# Signals that close the door. A briefing that repeats one of these is worse
# than a briefing with no lesson at all.
_FAILED: dict[str, tuple[str, ...]] = {
    "HARD_NO": (
        "nahi chahiye", "not interested", "mat bhejo", "koi zarurat nahi",
        "need nahi", "no requirement", "band karo",
        "नहीं चाहिए", "मत भेजो", "कोई जरूरत नहीं", "जरूरत नहीं", "इंटरेस्ट नहीं",
        "nahi bhejna", "na bhejo", "नहीं भेजना", "ਨਾ ਭੇਜੋ", "ਨਹੀਂ ਭੇਜਣਾ",
    ),
    "DO_NOT_CALL": (
        "call mat karo", "dobara mat", "phone mat", "don't call",
        "do not call", "number hata", "कॉल मत", "फोन मत", "दोबारा मत",
    ),
    "HAS_SUPPLIER": (
        "supplier hai", "pehle se hai", "already have", "hamara supplier",
        "existing supplier", "सप्लायर है", "पहले से है",
    ),
    "NO_COFFEE": (
        "coffee nahi", "chai", "no coffee", "hum coffee",
        "कॉफी नहीं", "चाय",
    ),
}

SIGNAL_LABELS = {
    "ASKED_PRICE": "rates",
    "ASKED_SAMPLE": "a sample",
    "ASKED_CATALOGUE": "the catalogue",
    "ASKED_MOQ": "minimum order quantity",
    "ASKED_VISIT": "a visit",
    "ASKED_TERMS": "GST bill / payment terms",
    "ACCEPTED": "the offer",
}

_DNC_RES = re.compile(r"\b(call mat|dobara mat|don'?t call|do not call|number hata|unsubscribe)\b", re.I)


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").lower()).strip()


def _quote(lines: list[str], needle: str) -> str:
    """First user line containing the needle, trimmed for evidence."""
    n = needle.lower()
    for ln in lines:
        if n in ln.lower():
            return ln[:MAX_QUOTE]
    return ""


def _user_lines(transcript: str) -> list[str]:
    out = []
    for raw in (transcript or "").splitlines():
        line = raw.strip()
        low = line.lower()
        if low.startswith("user:") or low.startswith("customer:"):
            out.append(line.split(":", 1)[1].strip())
    return [x for x in out if x]


def mine(transcript: str | None) -> dict[str, Any]:
    """Extract signals, lessons and evidence from one call transcript."""
    if not transcript or len(transcript.strip()) < 20:
        return {}
    users = _user_lines(transcript)
    if not users:
        return {}
    blob = _norm(" ".join(users))
    worked: list[str] = []
    failed: list[str] = []
    quotes: dict[str, str] = {}

    for name, phrases in _WORKED.items():
        hit = next((p for p in phrases if p in blob), None)
        if hit:
            worked.append(name)
            q = _quote(users, hit)
            if q:
                quotes[name] = q
    for name, phrases in _FAILED.items():
        hit = next((p for p in phrases if p in blob), None)
        if hit:
            failed.append(name)
            q = _quote(users, hit)
            if q:
                quotes[name] = q

    # A one-word answer ("haan", "ji") is not an acknowledgement of the offer;
    # it is usually a confused pickup. Only count engagement once the caller
    # actually said something substantive.
    substantive = [u for u in users if len(u.strip()) > 6]
    if len(substantive) == 0:
        failed.append("NO_ENGAGEMENT")

    objections: list[str] = []
    if "HAS_SUPPLIER" in failed:
        objections.append("EXISTING_SUPPLIER")
    if "NO_COFFEE" in failed:
        objections.append("NO_NEED")
    if "ASKED_PRICE" in worked:
        # Raising price is an objection only when the call ended without a
        # next step; otherwise it is the strongest buying signal we get.
        pass

    return {
        "objections": objections,
        "lessons": {"worked": worked[:MAX_WORKED], "failed": failed[:MAX_FAILED]},
        "evidence": {
            "listening": {
                "user_turns": len(users),
                "substantive_turns": len(substantive),
                "signals": worked[:MAX_WORKED],
                "refusals": failed[:MAX_FAILED],
                "quotes": quotes,
            }
        },
        "dnc_request": bool(_DNC_RES.search(blob)),
        "user_turns": len(users),
    }

