"""14 Nov 2026: AI-call WhatsApp opt-ins must (i) really be subscribed in
Klaviyo (verified, one plain retry, failures logged) and (ii) get ONE first
WhatsApp draft that only the auto_send gates can approve. No live calls."""
import json
from datetime import datetime
import pytest

from app.services import klaviyo_sync as k


class R:
    def __init__(s, code, data=None):
        s.status_code = code; s._d = data or {}; s.headers = {}; s.text = json.dumps(s._d)
    def json(s): return s._d


def sub(consent, can=True):
    return R(200, {"data": {"attributes": {"subscriptions": {"whatsapp": {"marketing": {
        "consent": consent, "can_receive": can}}}}}})


class Sess:
    def __init__(s, script): s.script = list(script); s.calls = []
    def request(s, method, url, headers=None, data=None, timeout=None):
        s.calls.append((method, url.split("/api")[1], json.loads(data) if data else None))
        return s.script.pop(0) if s.script else R(202)


LEAD = {"id": 9101, "company": "Test Office", "contact_name": "", "city": "Agra",
        "segment": "corporate_office", "phone": "9876543210", "whatsapp_number": "+919876543210",
        "consent_call_ref": "ppp-9101-abc", "consent_at": "2026-11-14T11:05:00+00:00"}


@pytest.fixture(autouse=True)
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("KLAVIYO_PRIVATE_KEY", "pk_test")
    monkeypatch.setattr(k, "MARKER", tmp_path / "m.json")
    monkeypatch.setattr(k, "CONSENT_FAILURES", tmp_path / "fail.jsonl")
    from app.services import whatsapp_drafts
    monkeypatch.setattr(whatsapp_drafts, "STORE", tmp_path / "drafts.json")
    monkeypatch.delenv("KLAVIYO_WA_AUTO_DRAFT", raising=False)
    return tmp_path


def nosleep(_): pass


def test_verified_on_first_read_no_retry():
    s = Sess([sub("SUBSCRIBED")])
    out = k.ensure_consent_applied(LEAD, "P1", session=s, sleep=nosleep, waits=(0,))
    assert out["verified"] and [c[0] for c in s.calls] == ["GET"]


def test_unapplied_historical_gets_one_plain_subscribe_then_verified():
    s = Sess([sub("NEVER_SUBSCRIBED", False), R(202), sub("SUBSCRIBED")])
    out = k.ensure_consent_applied(LEAD, "P1", session=s, sleep=nosleep, waits=(0,))
    assert out["verified"] and "plain_subscribe" in out["steps"]
    job = s.calls[1][2]["data"]["attributes"]
    assert "historical_import" not in job                       # plain subscribe
    m = job["profiles"]["data"][0]["attributes"]["subscriptions"]["whatsapp"]["marketing"]
    assert m == {"consent": "SUBSCRIBED"}                        # no consented_at
    assert "relationships" not in job and "ppp-9101-abc" in job["custom_source"]


def test_still_not_applied_is_logged_masked(env):
    s = Sess([sub("NEVER_SUBSCRIBED", False), R(202), sub("NEVER_SUBSCRIBED", False)])
    out = k.ensure_consent_applied(LEAD, "P1", session=s, sleep=nosleep, waits=(0,))
    assert not out["verified"] and "NOT applied" in out["error"]
    rows = (env / "fail.jsonl").read_text()
    assert "9876543210" not in rows and "3210" in rows


def test_unsubscribed_is_never_overridden(env):
    s = Sess([sub("UNSUBSCRIBED", False)])
    out = k.ensure_consent_applied(LEAD, "P1", session=s, sleep=nosleep, waits=(0,))
    assert not out["verified"] and [c[0] for c in s.calls] == ["GET"]


def test_queue_first_whatsapp_creates_one_pending_draft_and_dedupes():
    from app.services import whatsapp_drafts
    out = k.queue_first_whatsapp(LEAD)
    d = whatsapp_drafts.all_drafts()[out["draft_id"]]
    assert d["status"] == "PENDING" and d["params"]["followup_type"] == "first"
    assert d["params"]["source"] == k.OPTIN_SOURCE and d["template_key"] == "pb_b2b_fullrange_hinglish"
    assert "review_text" not in d["params"]                     # no copy travels
    assert k.queue_first_whatsapp(LEAD)["skipped"].startswith("WhatsApp draft")
    assert len(whatsapp_drafts.all_drafts()) == 1


def test_no_draft_after_a_sent_one(monkeypatch):
    from app.services import whatsapp_drafts
    did = whatsapp_drafts.create(9101, "pb_b2b_fullrange_hinglish", {})
    whatsapp_drafts.mark_sent(did, "pb-wa-9101-x")
    assert "already SENT" in k.queue_first_whatsapp(LEAD)["skipped"]


@pytest.mark.parametrize("extra,why", [({"do_not_call": True}, "do_not_call"),
                                        ({"whatsapp_verified": False}, "not on WhatsApp")])
def test_no_draft_for_dnc_or_not_on_whatsapp(extra, why):
    assert why in k.queue_first_whatsapp({**LEAD, **extra})["skipped"]


def test_auto_draft_switch_off(monkeypatch):
    monkeypatch.setenv("KLAVIYO_WA_AUTO_DRAFT", "0")
    assert k.queue_first_whatsapp(LEAD)["draft_id"] is None


def test_sync_and_follow_drafts_only_after_verified_consent():
    from app.services import whatsapp_drafts
    # profile, consent job, event, then verification reads NOT applied twice
    # (1 Dec 2026: no list add since 25 Nov - opt-ins only fire the catalogue event)
    s = Sess([R(200, {"data": {"id": "P1"}}), R(202), R(202),
              sub("NEVER_SUBSCRIBED", False), R(202), sub("NEVER_SUBSCRIBED", False)])
    res = k.sync_and_follow(LEAD, session=s, sleep=nosleep, waits=(0,))
    assert res["ok"] and not res["consent"]["verified"] and "draft" not in res
    assert whatsapp_drafts.all_drafts() == {}
    s2 = Sess([R(200, {"data": {"id": "P2"}}), R(202), R(202), sub("SUBSCRIBED")])
    res2 = k.sync_and_follow({**LEAD, "id": 9102}, session=s2, sleep=nosleep, waits=(0,))
    assert res2["consent"]["verified"] and res2["draft"]["draft_id"]


def test_snapshot_carries_gate_fields():
    class L: id = 1; whatsapp_verified = False; do_not_call = True
    snap = k.lead_snapshot(L())
    assert snap["whatsapp_verified"] is False and snap["do_not_call"] is True


def test_whatsapp_klaviyo_retry_uses_plain_subscribe(monkeypatch):
    from app.services import whatsapp_klaviyo as w
    sent = []
    class Resp:
        def __init__(s, code, d=None): s.status_code = code; s._d = d or {}
        def json(s): return s._d
    monkeypatch.setattr(w.httpx, "post", lambda url, json=None, **kw: (sent.append((url, json)),
                        Resp(200, {"data": {"id": "P1"}}) if "profile-import" in url else Resp(202))[1])
    monkeypatch.setattr(w, "_key", lambda: "pk")
    class Lead: id = 9101
    c = w.CallConsent(consented_at=datetime(2026, 11, 14, 11, 5), call_id="ppp-9101-abc")
    w.subscribe(Lead(), "+919876543210", c, "P1", historical=True)
    w.subscribe(Lead(), "+919876543210", c, "P1", historical=False)
    jobs = [j["data"]["attributes"] for u, j in sent if "bulk-create" in u]
    assert jobs[0]["historical_import"] is True
    assert "historical_import" not in jobs[1]
    assert "consented_at" not in jobs[1]["profiles"]["data"][0]["attributes"]["subscriptions"]["whatsapp"]["marketing"]


def test_whatsapp_klaviyo_never_resubscribes_unsubscribed(monkeypatch):
    from app.services import whatsapp_klaviyo as w
    monkeypatch.setattr(w, "wa_status", lambda phone, timeout=15.0: ("P1", False, "UNSUBSCRIBED"))
    monkeypatch.setattr(w, "subscribe", lambda *a, **kw: pytest.fail("must not subscribe"))
    class Lead: id = 9101
    c = w.CallConsent(consented_at=datetime(2026, 11, 14, 11, 5), call_id="x")
    ok, why = w.ensure_subscribed(Lead(), "+919876543210", c)
    assert not ok and "UNSUBSCRIBED" in why


def test_evaluate_whatsapp_only_source_and_window(monkeypatch):
    from app.services import auto_send, whatsapp_drafts
    whatsapp_drafts.create(9101, "pb_b2b_fullrange_hinglish", {"followup_type": "first", "source": k.OPTIN_SOURCE})
    whatsapp_drafts.create(9102, "pb_b2b_fullrange_hinglish", {"followup_type": "first"})
    monkeypatch.setattr(auto_send, "in_window", lambda now=None: False)
    class DB:
        def query(s, *a): raise AssertionError("no lead lookup outside the window")
    rep = auto_send.evaluate_whatsapp(DB(), dry_run=False, only_source=k.OPTIN_SOURCE)
    assert len(rep["blocked"]) == 1 and "outside" in rep["blocked"][0][1] and rep["approved"] == []
    assert all(v["status"] == "PENDING" for v in whatsapp_drafts.all_drafts().values())
