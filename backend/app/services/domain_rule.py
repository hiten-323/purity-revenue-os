"""7-day per-domain email rule (29 Oct, Hiten).

At most one prospect email per company domain in any rolling 7 days.
Freemail addresses (gmail etc.) are keyed per address, not per domain.
Fails closed: any error means "do not send".

28 Nov 2026 (re-audit, Sr. Domestic SM on Hiten's instruction): the 7-day check
covers every channel, not only email. A prospect email is also held when a lead
with the same key (company email domain / website host, or the exact freemail
address) had, in the window, an AI call (call_history, except rows that never
dialled), a WhatsApp send (outbound_whatsapp sent/delivered/read, or a
WHATSAPP_QUEUED_TO_KLAVIYO event) or a LinkedIn / WhatsApp / call touch in
outreach_touches. LinkedIn touches made from the box are only seen here once
they are logged on the server.

28 Nov 2026 (CRO audit, evening): the same business is also matched by its
normalised name (business_key.name_key / email_name_key, so "The Sun Park" on
a gmail address matches sunparkresorts.com) and by phone (last 10 digits), and
queued holds (outreach_holds, exported from the box queue_status files) block
the send. recent_business_touch() gives the AI caller the same view.
"""
from datetime import datetime, timedelta

from app.services.business_key import domain_name_key, email_name_key, name_key, phone_key

WINDOW_DAYS = 7
# 8 Dec 2026 (Hiten): cold email cooldown matches the box rule (3-day email-only),
# while WINDOW_DAYS=7 stays unchanged for recent_business_touch() in the AI caller.
EMAIL_WINDOW_DAYS = 3
FREEMAIL = {
    "gmail.com", "googlemail.com", "yahoo.com", "yahoo.co.in", "yahoo.in",
    "hotmail.com", "outlook.com", "live.com", "msn.com", "rediffmail.com",
    "icloud.com", "me.com", "aol.com", "zoho.com", "zohomail.in",
    "protonmail.com", "proton.me", "ymail.com",
}


def key_for(email: str) -> str:
    e = (email or "").strip().lower()
    if "@" not in e:
        return ""
    dom = e.rsplit("@", 1)[1]
    return e if dom in FREEMAIL else "@" + dom


def _matches(addr, key):
    return bool(addr) and key_for(addr) == key


def check(db, email, now=None):
    """Return (ok, why). ok=False means hold this send."""
    try:
        key = key_for(email)
        if not key:
            return False, "DOMAIN RULE: no valid address"
        now = now or datetime.utcnow()
        cutoff = now - timedelta(days=EMAIL_WINDOW_DAYS)
        from app.models.models import WorkflowEvent, EmailDraft
        leads = _leads_for_address(db, key)
        from app.services.outreach_holds import held_reason
        hold = held_reason(email, *(_first(leads, "company"), _first(leads, "website")), now=now)
        if hold:
            return False, hold
        ids = _related_ids(db, leads, extra_name_key=email_name_key(email))
        for ev in db.query(WorkflowEvent).filter(
                WorkflowEvent.event_type == "EMAIL_SENT",
                WorkflowEvent.occurred_at >= cutoff).all():
            p = ev.payload if isinstance(ev.payload, dict) else {}
            if _matches(p.get("to"), key) or (ev.lead_id is not None and ev.lead_id in ids):
                return False, f"DOMAIN RULE: {key} already emailed in last {EMAIL_WINDOW_DAYS} days"
        for d in db.query(EmailDraft).filter(
                EmailDraft.status == "SENT",
                EmailDraft.sent_at >= cutoff).all():
            if _matches(d.recipient, key) or (d.lead_id is not None and d.lead_id in ids):
                return False, f"DOMAIN RULE: {key} already emailed in last {EMAIL_WINDOW_DAYS} days"
        return True, ""
    except Exception as exc:  # fail closed
        return False, f"DOMAIN RULE unavailable ({exc.__class__.__name__}); not sent"


def recent_business_touch(db, lead, now=None):
    """For the AI caller: the channel by which ANOTHER lead of the same business
    (same company domain / website, normalised name or phone) was touched in the
    last WINDOW_DAYS, else None. The lead's own planned sequence is not counted
    (its own retries follow cold_retry_policy). Raises on DB errors (caller fails closed)."""
    now = now or datetime.utcnow()
    cutoff = now - timedelta(days=WINDOW_DAYS)
    ids = _related_ids(db, [lead], shared_hosts=True) - {getattr(lead, "id", None)}
    if not ids:
        return None
    from app.models.models import WorkflowEvent, EmailDraft
    if db.query(EmailDraft.id).filter(EmailDraft.lead_id.in_(ids), EmailDraft.status == "SENT",
                                      EmailDraft.sent_at >= cutoff).first():
        return "email"
    if db.query(WorkflowEvent.id).filter(WorkflowEvent.lead_id.in_(ids), WorkflowEvent.event_type == "EMAIL_SENT",
                                         WorkflowEvent.occurred_at >= cutoff).first():
        return "email"
    return _other_channel_touch(db, ids, cutoff)


_NOT_A_TOUCH_CALLS = ("NOT_DIALLED", "DISPATCH_FAILED")
_WA_SENT = ("SENT", "DELIVERED", "READ", "sent", "delivered", "read")
_TOUCH_SENT = ("SENT", "sent", "DELIVERED", "delivered", "READ", "read", "SUCCESS", "success")


def _host(url):
    u = (url or "").strip().lower()
    u = u.split("://", 1)[-1].split("/", 1)[0].split(":", 1)[0]
    return u[4:] if u.startswith("www.") else u


def _leads_for_address(db, key):
    from app.models.models import B2BLead
    if key.startswith("@"):
        dom = key[1:]
        rows = db.query(B2BLead).filter(
            (B2BLead.email.ilike("%@" + dom)) | (B2BLead.website.ilike("%" + dom + "%"))).all()
        return [r for r in rows if _matches(r.email, key) or _host(r.website) == dom]
    rows = db.query(B2BLead).filter(B2BLead.email.ilike(key)).all()
    return [r for r in rows if _matches(r.email, key)]


def _first(leads, attr):
    for r in leads:
        v = getattr(r, attr, None)
        if v:
            return v
    return None


# 4 Dec 2026: a link to a social / link-in-bio / maps / site-builder profile identifies the PLATFORM,
# not a business. Lead #3110 (Shivpur Head Cafe, website instagram.com/p/...) was held as "same
# business contacted by call" because ~60 unrelated leads also list an instagram.com page.
# Applied only to the AI caller's recent_business_touch (shared_hosts=True); the email rule is unchanged.
# Kill switch: AI_SHARED_HOST_MATCH_FIX_ENABLED=0.
SHARED_HOSTS = frozenset({
    "instagram.com", "facebook.com", "fb.com", "fb.me", "m.facebook.com", "l.facebook.com", "wa.me",
    "api.whatsapp.com", "whatsapp.com", "linktr.ee", "linkin.bio", "bio.link", "beacons.ai", "youtube.com",
    "youtu.be", "twitter.com", "x.com", "linkedin.com", "pinterest.com", "tiktok.com", "google.com",
    "g.page", "goo.gl", "maps.app.goo.gl", "business.site", "godaddysites.com", "wixsite.com", "wix.com",
    "weebly.com", "blogspot.com", "wordpress.com", "sites.google.com", "zomato.com", "swiggy.com",
    "justdial.com", "indiamart.com", "tripadvisor.com", "tripadvisor.in", "booking.com", "magicpin.in",
    "dineout.co.in", "district.in", "sulekha.com", "yellowpages.in"})


def shared_host_fix_enabled() -> bool:
    import os
    return (os.getenv("AI_SHARED_HOST_MATCH_FIX_ENABLED", "1") or "1").strip().lower() not in ("0", "off", "false", "no")


def is_shared_host(host: str) -> bool:
    h = (host or "").strip().lower()
    return any(h == x or h.endswith("." + x) for x in SHARED_HOSTS)


def _lead_keys(r, shared_hosts=False):
    """(address keys, business-name keys, phone keys) of one lead."""
    em = getattr(r, "email", None)
    web = getattr(r, "website", None)
    if shared_hosts and shared_host_fix_enabled() and is_shared_host(_host(web)):
        web = None
    addr = {k for k in (key_for(em), ("@" + _host(web)) if _host(web) else "") if k}
    names = {k for k in (name_key(getattr(r, "company", None)), email_name_key(em), domain_name_key(web)) if k}
    phones = {k for k in (phone_key(getattr(r, "phone", None)), phone_key(getattr(r, "whatsapp_number", None))) if k}
    return addr, names, phones


def _related_ids(db, leads, extra_name_key="", shared_hosts=False):
    """Ids of every lead that is the same business as `leads`: same address key /
    website host, same normalised business name, or same phone."""
    from app.models.models import B2BLead
    addr, names, phones = set(), set(), set()
    for r in leads:
        a, n, ph = _lead_keys(r, shared_hosts)
        addr |= a; names |= n; phones |= ph
    if extra_name_key:
        names.add(extra_name_key)
    ids = {getattr(r, "id", None) for r in leads} - {None}
    if not (addr or names or phones):
        return ids
    for r in db.query(B2BLead.id, B2BLead.company, B2BLead.email, B2BLead.website,
                      B2BLead.phone, B2BLead.whatsapp_number).all():
        a, n, ph = _lead_keys(r, shared_hosts)
        if (a & addr) or (n & names) or (ph & phones):
            ids.add(r.id)
    return ids


def _other_channel_touch(db, ids, cutoff):
    """Name of the first non-email channel that touched any of these leads since cutoff, else None."""
    ids = list(ids or ())
    if not ids:
        return None
    from app.models.models import CallHistory, OutboundWhatsApp, WorkflowEvent
    from app.services.smart_outreach import OutreachTouch
    if db.query(CallHistory.id).filter(
            CallHistory.lead_id.in_(ids), CallHistory.call_date >= cutoff,
            ~CallHistory.status.in_(_NOT_A_TOUCH_CALLS)).first():
        return "call"
    if db.query(OutboundWhatsApp.id).filter(
            OutboundWhatsApp.lead_id.in_(ids), OutboundWhatsApp.status.in_(_WA_SENT),
            ((OutboundWhatsApp.sent_at >= cutoff) | (OutboundWhatsApp.created_at >= cutoff))).first():
        return "whatsapp"
    if db.query(WorkflowEvent.id).filter(
            WorkflowEvent.lead_id.in_(ids), WorkflowEvent.event_type == "WHATSAPP_QUEUED_TO_KLAVIYO",
            WorkflowEvent.occurred_at >= cutoff).first():
        return "whatsapp"
    t = db.query(OutreachTouch.channel).filter(
        OutreachTouch.lead_id.in_(ids), OutreachTouch.channel != "email",
        OutreachTouch.status.in_(_TOUCH_SENT), OutreachTouch.occurred_at >= cutoff).first()
    if t:
        return str(t[0]).lower()
    return None
