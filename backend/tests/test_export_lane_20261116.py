"""16 Nov 2026 (Hiten 9:14 PM IST via CRO): export_send.py reserves and counts against
the EXPORT lane and the combined 30/day total, never DOMESTIC.

1 Dec 2026 9:02 PM IST (Hiten "Yes align"): from 29 Nov, Friday Export 30 / Domestic 0,
Mon-Thu & Sat Domestic 30 / Export 0; export_lane.effective_cap follows that day-split
(script DAILY_CAP=30, the lower of script cap and today's lane cap wins). Pre-29 Nov
20/10 behaviour is still covered in test_sendgate30_lanes_20261116.py (frozen to 17 Nov).

No mail is sent: SMTP is replaced by a fake inside email_sender.
"""
import csv
import importlib.util
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.services import email_sender as es
from app.services import export_lane
from app.services import human_pace as hp

BE = Path(__file__).resolve().parents[1]

# 2026-12-01 09:00 UTC = 14:30 IST (Tue); Friday is +3 days (same stamps as test_sendgate30).
TUE_DEC = 1796115600.0
FRI_DEC = TUE_DEC + 3 * 86400  # 2026-12-04 14:30 IST (Fri)


def _freeze(monkeypatch, ts: float):
    """Make now-less helpers and send_export/reserve_server_slot use a fixed IST instant."""
    real_today, real_ist = hp._today, hp._ist_date
    real_send, real_rss, real_rel = export_lane.send_export, hp.reserve_server_slot, hp.release_server_slot
    monkeypatch.setattr(hp.time, "time", lambda: ts)
    monkeypatch.setattr(hp, "_today", lambda now=None: real_today(ts if now is None else now))
    monkeypatch.setattr(hp, "_ist_date", lambda now=None: real_ist(ts if now is None else now))
    monkeypatch.setattr(
        export_lane, "send_export",
        lambda email, send_fn=None, now=None: real_send(email, send_fn=send_fn, now=ts if now is None else now),
    )
    monkeypatch.setattr(hp, "reserve_server_slot", lambda now=None: real_rss(ts if now is None else now))
    monkeypatch.setattr(hp, "release_server_slot", lambda now=None: real_rel(ts if now is None else now))


@pytest.fixture
def env(tmp_path, monkeypatch):
    led = tmp_path / "box_email_sends.jsonl"
    monkeypatch.setenv("EMAIL_BOX_LEDGER_FILE", str(led))
    monkeypatch.setenv("EMAIL_DAILY_STATE_FILE", str(tmp_path / "daily.json"))
    monkeypatch.delenv("EMAIL_DAILY_DB_FILE", raising=False)
    monkeypatch.delenv("EMAIL_DAILY_CAP", raising=False)
    # Cap-arithmetic only; the 28 Nov one-in-flight / 3-min shared gap has its own tests.
    monkeypatch.setenv("EMAIL_SHARED_PACING", "0")
    calls = {"impl": 0, "seen_during_send": []}

    def fake_impl(outcome="sent"):
        def impl(email):
            calls["impl"] += 1
            ok, why = hp.reserve_server_slot()          # the real email_sender gate call
            calls["seen_during_send"].append(_lines(led))
            if not ok:
                email.status, email.error = "failed", why
                return email
            if outcome == "raise":
                raise RuntimeError("smtp exploded")
            if outcome == "sent":
                email.status = "sent"
                try:                                     # the real email_sender post-SMTP count
                    hp.record_daily_sent()               # (email_sender swallows errors here too)
                except Exception:
                    pass
            else:
                email.status, email.error = "failed", "550 mailbox unavailable"
            return email
        return impl

    def use(outcome="sent"):
        monkeypatch.setattr(es, "_send_email_impl", fake_impl(outcome))
    use("sent")
    return SimpleNamespace(led=led, tmp=tmp_path, calls=calls, use=use)


@pytest.fixture
def on_friday(monkeypatch):
    _freeze(monkeypatch, FRI_DEC)


@pytest.fixture
def on_tuesday(monkeypatch):
    _freeze(monkeypatch, TUE_DEC)


def _lines(p):
    return [json.loads(l) for l in open(p)] if Path(p).exists() else []


def _mail(to="buyer@gulf-traders.ae"):
    return es.OutreachEmail(to_email=to, to_name="Gulf Traders", company="Gulf Traders",
                            subject="Indian instant coffee in glass jars, distribution enquiry for the UAE",
                            body_text="Dear Buying Team", lead_id=None)


def _seed(led, n, bot, reserved=False):
    day = hp._today()
    with open(led, "a") as f:
        for i in range(n):
            r = {"id": f"seed-{bot}-{i}-{reserved}", "day": day, "ts": f"{day} 10:00:00", "bot": bot,
                 "lane": hp.bot_lane(bot)}
            if reserved:
                r.update(reserved=1, exp=hp.time.time() + 600)
            else:
                r["rcpt_sha1"] = "x"
            f.write(json.dumps(r) + "\n")


def _set_server(tmp, n):
    (tmp / "daily.json").write_text(json.dumps({"day": hp._today(), "count": n}))


def test_effective_cap_follows_day_split():
    # Pre-29 Nov (17 Nov Tue): EXPORT 10
    assert hp.EXPORT_LANE_MAX == 10
    assert export_lane.effective_cap(20, now=1794906000.0) == 10
    assert export_lane.effective_cap(6, now=1794906000.0) == 6
    assert export_lane.effective_cap(0, now=1794906000.0) == 0
    # From 29 Nov: Friday 30, every other day 0; script cap may lower, never raise.
    assert export_lane.effective_cap(30, now=FRI_DEC) == 30
    assert export_lane.effective_cap(20, now=FRI_DEC) == 20
    assert export_lane.effective_cap(40, now=FRI_DEC) == 30
    assert export_lane.effective_cap(0, now=FRI_DEC) == 0
    assert export_lane.effective_cap(30, now=TUE_DEC) == 0
    assert export_lane.effective_cap(30, now=TUE_DEC + 4 * 86400) == 0  # Sat


def test_export_send_reserves_export_and_counts_export(env, on_friday):
    res = export_lane.send_export(_mail())
    assert res.status == "sent"
    during = env.calls["seen_during_send"][0]
    assert len(during) == 1 and during[0]["lane"] == "EXPORT" and during[0]["reserved"] == 1
    assert during[0]["id"].startswith("xsend-") and during[0]["bot"] == "Export"
    assert hp.box_lane_counts()["EXPORT"] == 1
    assert hp.server_daily_count() == 0 and hp.domestic_count() == 0 and hp.daily_count() == 1
    assert hp.reserved_counts()["EXPORT"] == 0 and hp.reserved_counts()["DOMESTIC"] == 0
    # no DOMESTIC/server reservation was ever written
    assert all(r.get("lane") == "EXPORT" for r in _lines(env.led))


def test_server_functions_restored_after_export_send(env, on_friday):
    a, b = hp.reserve_server_slot, hp.record_daily_sent
    export_lane.send_export(_mail())
    env.use("fail"); export_lane.send_export(_mail())
    env.use("raise")
    with pytest.raises(RuntimeError):
        export_lane.send_export(_mail())
    assert hp.reserve_server_slot is a and hp.record_daily_sent is b


def test_blocked_at_export_30_on_friday(env, on_friday):
    _seed(env.led, 30, "Export")
    res = export_lane.send_export(_mail())
    # Friday export cap 30 also fills the combined 30, so the total-cap check fires first.
    assert res.status == "held" and res.error.startswith("HELD")
    assert "export lane cap 30" in res.error or "daily email cap 30" in res.error
    assert env.calls["impl"] == 0                 # never reached the send
    assert hp.box_lane_counts()["EXPORT"] == 30 and hp.reserved_counts()["EXPORT"] == 0
    ok, why = hp.daily_cap_ok()
    assert not ok and ("daily email cap 30" in why or "domestic paused on Friday" in why)


def test_export_held_on_tuesday_even_with_domestic_room(env, on_tuesday):
    _set_server(env.tmp, 3)                       # domestic 3/30: plenty of room
    res = export_lane.send_export(_mail())
    assert res.status == "held" and "export sends only on Friday" in res.error
    assert env.calls["impl"] == 0
    assert hp.daily_cap_ok()[0]                   # a normal server send would still go through


def test_vrini_box_sends_share_the_export_30(env, on_friday):
    _seed(env.led, 20, "Vrini"); _seed(env.led, 9, "Export")
    assert export_lane.send_export(_mail()).status == "sent"          # 30th export slot
    assert export_lane.send_export(_mail()).status == "held"          # 31st refused


def test_live_export_reservations_count(env, on_friday):
    _seed(env.led, 29, "Export"); _seed(env.led, 1, "Vrini", reserved=True)
    res = export_lane.send_export(_mail())
    assert res.status == "held" and ("export lane cap 30" in res.error or "daily email cap 30" in res.error)


def test_blocked_at_total_30(env, on_friday):
    _set_server(env.tmp, 20)                       # counted in the combined 30 (e.g. earlier replies)
    _seed(env.led, 9, "Export")                    # export 9/30: lane has room
    _seed(env.led, 1, "HoReCa", reserved=True)     # live reservation -> total 30
    res = export_lane.send_export(_mail())
    assert res.status == "held" and "daily email cap 30" in res.error
    assert env.calls["impl"] == 0


def test_total_30_from_domestic_and_box(env, on_friday):
    _set_server(env.tmp, 15); _seed(env.led, 5, "HoReCa"); _seed(env.led, 10, "Vrini")
    res = export_lane.send_export(_mail())
    assert res.status == "held" and ("daily email cap 30" in res.error or "export lane cap" in res.error)


@pytest.mark.parametrize("outcome", ["fail", "raise"])
def test_failed_send_releases_its_slot(env, on_friday, outcome):
    env.use(outcome)
    if outcome == "raise":
        with pytest.raises(RuntimeError):
            export_lane.send_export(_mail())
    else:
        assert export_lane.send_export(_mail()).status == "failed"
    rows = _lines(env.led)
    assert any(r.get("released") for r in rows)
    assert hp.reserved_counts()["EXPORT"] == 0 and hp.box_lane_counts()["EXPORT"] == 0
    assert hp.daily_count() == 0
    # the released slot is usable again: 30 more export sends fit, the 31st does not
    env.use("sent")
    for _ in range(30):
        assert export_lane.send_export(_mail()).status == "sent"
    assert export_lane.send_export(_mail()).status == "held"


def test_ledger_write_failure_after_smtp_still_counts(env, on_friday, monkeypatch):
    real = hp.commit_box_send
    n = {"c": 0}
    def flaky(*a, **k):
        n["c"] += 1
        if n["c"] == 1:
            raise OSError("disk")
        return real(*a, **k)
    monkeypatch.setattr(hp, "commit_box_send", flaky)
    assert export_lane.send_export(_mail()).status == "sent"
    assert hp.box_lane_counts()["EXPORT"] == 1            # committed on retry, not released


def test_normal_server_send_still_counts_domestic(env, on_tuesday):
    res = es.send_email(_mail("buyer@punjab-mart.in"))
    assert res.status == "sent"
    during = env.calls["seen_during_send"][0]
    assert len(during) == 1 and during[0]["lane"] == "DOMESTIC" and during[0]["bot"] == "Server"
    assert hp.server_daily_count() == 1 and hp.domestic_count() == 1
    assert hp.box_lane_counts()["EXPORT"] == 0
    assert hp.reserved_counts()["DOMESTIC"] == 0           # server reservation released after the send


def test_server_send_blocked_at_domestic_30_on_tuesday(env, on_tuesday):
    _set_server(env.tmp, 30)
    res = es.send_email(_mail("buyer@punjab-mart.in"))
    # 30 domestic also fills the combined 30, so the total-cap check fires first.
    assert res.status == "failed" and ("domestic lane cap 30" in res.error or "daily email cap 30" in res.error)
    # Export is closed on Tuesday, even with the total already full
    held = export_lane.send_export(_mail())
    assert held.status == "held"
    assert "export sends only on Friday" in held.error or "daily email cap 30" in held.error


def test_domestic_paused_on_friday_while_export_has_room(env, on_friday):
    res = es.send_email(_mail("buyer@punjab-mart.in"))
    assert res.status == "failed" and "domestic paused on Friday" in res.error
    assert export_lane.send_export(_mail()).status == "sent"   # export lane independent


# ── scripts/export_send.py end to end (imported, never run as __main__; sending faked) ──
def _load_script(monkeypatch):
    import dotenv
    monkeypatch.setattr(dotenv, "load_dotenv", lambda *a, **k: False)   # never read the live .env
    monkeypatch.chdir(BE)
    spec = importlib.util.spec_from_file_location("export_send_under_test", BE / "scripts" / "export_send.py")
    mod = importlib.util.module_from_spec(spec)
    monkeypatch.setattr(sys, "argv", ["export_send.py", "UAE"])
    spec.loader.exec_module(mod)      # main() is guarded by __name__ == '__main__'
    return mod


def _run_script(env, monkeypatch, n_leads=35):
    mod = _load_script(monkeypatch)
    leads = env.tmp / "leads.csv"
    with open(leads, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["Market", "Public email", "Priority", "Company", "City"])
        w.writeheader()
        for i in range(n_leads):
            w.writerow({"Market": "UAE", "Public email": f"buy{i}@importer{i}.ae", "Priority": f"{i:02d}",
                        "Company": f"Importer {i}", "City": "Dubai"})
    mod.LEADS, mod.LOG = str(leads), str(env.tmp / "export_log.csv")
    mod.in_hours = lambda m: True
    mod.already_contacted = lambda e, c: None
    mod.check_send_allowed = lambda db: SimpleNamespace(allowed=True, reason="ok")
    mod.SessionLocal = lambda: None
    mod.time = SimpleNamespace(sleep=lambda s: None)
    mod.main()
    rows = list(csv.DictReader(open(mod.LOG))) if Path(mod.LOG).exists() else []
    return mod, rows


def test_script_effective_cap_and_wiring(env, on_friday, monkeypatch):
    mod = _load_script(monkeypatch)
    assert mod.DAILY_CAP == 30 and mod._effective_cap() == 30
    src = (BE / "scripts" / "export_send.py").read_text()
    assert "export_lane.send_export(e)" in src and "res=send_email(e)" not in src
    assert "if __name__=='__main__': main()" in src


def test_script_effective_cap_is_zero_on_tuesday(env, on_tuesday, monkeypatch):
    mod = _load_script(monkeypatch)
    assert mod.DAILY_CAP == 30 and mod._effective_cap() == 0


def test_script_run_stops_at_export_30(env, on_friday, monkeypatch):
    _, rows = _run_script(env, monkeypatch)
    assert sum(r["status"] == "sent" for r in rows) == 30
    assert hp.box_lane_counts()["EXPORT"] == 30 and hp.domestic_count() == 0
    assert hp.reserved_counts()["EXPORT"] == 0


def test_script_run_shares_lane_with_box_export_bots(env, on_friday, monkeypatch, capsys):
    _seed(env.led, 27, "Vrini")                     # box export bots already used 27 of 30
    _, rows = _run_script(env, monkeypatch)
    assert sum(r["status"] == "sent" for r in rows) == 3
    assert rows[-1]["status"] == "held"
    assert "export lane cap 30" in rows[-1]["detail"] or "daily email cap 30" in rows[-1]["detail"]
    assert hp.box_lane_counts()["EXPORT"] == 30 and hp.domestic_count() == 0


def test_script_run_blocked_by_total_30(env, on_friday, monkeypatch):
    _set_server(env.tmp, 20); _seed(env.led, 8, "Vrini")   # total 28, export 8
    _, rows = _run_script(env, monkeypatch)
    assert sum(r["status"] == "sent" for r in rows) == 2   # 29, 30 then the 30 total holds
    assert rows[-1]["status"] == "held" and "daily email cap 30" in rows[-1]["detail"]


def test_script_run_sends_nothing_on_tuesday(env, on_tuesday, monkeypatch):
    _, rows = _run_script(env, monkeypatch, n_leads=5)
    assert rows == [] or sum(r["status"] == "sent" for r in rows) == 0
    assert hp.box_lane_counts()["EXPORT"] == 0 and hp.domestic_count() == 0


def test_email_sender_still_calls_the_swapped_hooks_by_module_attribute():
    # export_lane swaps human_pace.reserve_server_slot / record_daily_sent for one call; that only works while
    # email_sender looks them up on the module at send time.
    src = (BE / "app" / "services" / "email_sender.py").read_text()
    assert "_hpd.reserve_server_slot()" in src and "_hpd2.record_daily_sent()" in src
