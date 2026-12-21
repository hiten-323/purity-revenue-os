"""16 Dec 2026 (Hiten t926u "all"): catalogue-not-delivered alert (call_intelligence/catalogue_delivery_alert.py)."""
import json
from datetime import datetime, timedelta
from types import SimpleNamespace as NS

import pytest

from app.services.call_intelligence import catalogue_delivery_alert as cda

T0 = datetime(2026, 12, 17, 6, 0)     # opt-in call end (11:30 IST)


class FakeDB:
    def __init__(self, leads):
        self.leads = leads
    def get(self, model, lid):
        return self.leads.get(lid)
    def execute(self, *a, **k):
        raise RuntimeError("no sql in unit test")
    def rollback(self):
        pass


@pytest.fixture
def env(tmp_path, monkeypatch):
    st = tmp_path / "state.json"
    monkeypatch.setenv("CATALOGUE_DELIVERY_ALERT_STATE_FILE", str(st))
    monkeypatch.delenv("CATALOGUE_DELIVERY_ALERT_ENABLED", raising=False)
    calls = {"optins": [{"call_result_id": 9001, "lead_id": 3299, "t": T0}]}
    monkeypatch.setattr(cda, "due_optins", lambda db, now, since: [c for c in calls["optins"] if c["t"] >= since and c["t"] <= now - cda.wait()])
    monkeypatch.setattr(cda, "server_view", lambda db, lid, t: "Klaviyo reported 'Failed to Deliver WhatsApp' (vendor error 131026)")
    db = FakeDB({3299: NS(id=3299, company="MeeMoo", city="Mansa", phone="+91 98765 41927", consent_phone=None, whatsapp_number=None)})
    return st, calls, db


def test_first_run_only_activates_no_retro_alert(env):
    st, calls, db = env
    sent = []
    rep = cda.run(db, now=T0 + timedelta(hours=2), sender=lambda s, b: sent.append((s, b)) or {"sent": True}, fetch=lambda since: [])
    assert "activated" in rep and not sent
    rep = cda.run(db, now=T0 + timedelta(hours=3), sender=lambda s, b: sent.append((s, b)) or {"sent": True}, fetch=lambda since: [])
    assert not sent and rep["checked"] == 0      # the opt-in predates activation


def _activate(st, at):
    st.write_text(json.dumps({"activated_at": at.isoformat(), "done": {}}))


def test_miss_alerts_once_with_last4_only(env):
    st, calls, db = env
    _activate(st, T0 - timedelta(hours=1))
    sent = []
    snd = lambda s, b: sent.append((s, b)) or {"sent": True}
    assert cda.run(db, now=T0 + timedelta(minutes=20), sender=snd, fetch=lambda since: [])["checked"] == 0  # <30 min
    rep = cda.run(db, now=T0 + timedelta(minutes=31), sender=snd, fetch=lambda since: [])
    assert rep["missed"] == 1 and rep["sent"] and len(sent) == 1
    subj, body = sent[0]
    assert "MeeMoo, Mansa" in subj and "ending 1927" in subj and "9876541927" not in body and "98765" not in body
    assert "nothing was sent to the lead" in body
    cda.run(db, now=T0 + timedelta(minutes=45), sender=snd, fetch=lambda since: [])
    assert len(sent) == 1                        # no repeat


def test_received_event_means_no_alert(env):
    st, calls, db = env
    _activate(st, T0 - timedelta(hours=1))
    sent = []
    ev = [{"at": T0 + timedelta(minutes=2), "ext": "lead-3299", "to10": "", "flow": "TUrAGc"}]
    rep = cda.run(db, now=T0 + timedelta(minutes=40), sender=lambda s, b: sent.append(1) or {"sent": True}, fetch=lambda since: ev)
    assert rep["delivered"] == 1 and not sent
    ev2 = [{"at": T0 + timedelta(minutes=2), "ext": "", "to10": "9876541927", "flow": "TUrAGc"}]
    _activate(st, T0 - timedelta(hours=1))
    assert cda.run(db, now=T0 + timedelta(minutes=40), sender=lambda s, b: sent.append(1) or {"sent": True}, fetch=lambda since: ev2)["delivered"] == 1
    old = [{"at": T0 - timedelta(hours=3), "ext": "lead-3299", "to10": "", "flow": "TUrAGc"}]   # an earlier delivery does not count
    _activate(st, T0 - timedelta(hours=1))
    assert cda.run(db, now=T0 + timedelta(minutes=40), sender=lambda s, b: sent.append(1) or {"sent": True}, fetch=lambda since: old)["missed"] == 1


def test_send_refused_is_retried_and_klaviyo_error_skips(env):
    st, calls, db = env
    _activate(st, T0 - timedelta(hours=1))
    rep = cda.run(db, now=T0 + timedelta(minutes=35), sender=lambda s, b: {"sent": False, "reason": "pacing"}, fetch=lambda since: [])
    assert rep["sent"] is False
    def boom(since):
        raise RuntimeError("klaviyo down")
    assert cda.run(db, now=T0 + timedelta(minutes=45), sender=lambda s, b: {"sent": True}, fetch=boom)["error"]
    sent = []
    rep = cda.run(db, now=T0 + timedelta(minutes=55), sender=lambda s, b: sent.append(1) or {"sent": True}, fetch=lambda since: [])
    assert rep["sent"] and len(sent) == 1


def test_kill_switch(env, monkeypatch):
    st, calls, db = env
    monkeypatch.setenv("CATALOGUE_DELIVERY_ALERT_ENABLED", "0")
    assert cda.run(db, now=T0 + timedelta(hours=1)) == {"enabled": False}
