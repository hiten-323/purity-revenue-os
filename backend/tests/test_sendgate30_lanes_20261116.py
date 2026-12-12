"""16 Nov 2026, Hiten 9:13 PM + 9:14 PM IST (via CRO): total 30/day, DOMESTIC 20, EXPORT 10,
check + log atomic (reserve-on-check, release on failure)."""
import json
import multiprocessing as mp
import os

import pytest

from app.services import human_pace as hp

NOW = 1794906000.0  # 2026-11-17 09:00 UTC = 14:30 IST (Tue)


@pytest.fixture
def led(tmp_path, monkeypatch):
    f = tmp_path / "count.json"
    monkeypatch.setenv("EMAIL_DAILY_STATE_FILE", str(f))
    p = tmp_path / "box.jsonl"; p.write_text("")
    monkeypatch.setenv("EMAIL_BOX_LEDGER_FILE", str(p))
    monkeypatch.delenv("EMAIL_DAILY_DB_FILE", raising=False)
    monkeypatch.setenv("EMAIL_DAILY_CAP", "20")
    # 1 Dec 2026: cap-arithmetic tests; the 28 Nov one-in-flight / 3-min shared
    # gap has its own tests (test-only switch, production cannot turn it off).
    monkeypatch.setenv("EMAIL_SHARED_PACING", "0")
    def server(n):
        f.write_text(json.dumps({"day": hp._today(NOW), "count": n}))
    def box(bot, n, prefix="b"):
        with open(p, "a") as fh:
            for i in range(n):
                fh.write(json.dumps({"id": f"{prefix}{bot}{i}", "day": hp._today(NOW), "ts": "x", "bot": bot, "rcpt_sha1": "h"}) + "\n")
    return {"server": server, "box": box, "path": p}


def test_limits_read_back():
    assert hp.EMAIL_DAILY_HARD_MAX == 30 and hp.DOMESTIC_LANE_MAX == 20 and hp.EXPORT_LANE_MAX == 10


def test_lane_mapping_and_unknown_refused(led):
    for b in ("Server", "HoReCa", "horeca", "B-B OUTREACH", "B-B-OUTREACH", "Distributor Hunter",
              "DistributorHunter", "Tech & Automation", "Tech-Automation"):
        assert hp.bot_lane(b) == "DOMESTIC", b
    for b in ("Export", "Vrini"):
        assert hp.bot_lane(b) == "EXPORT", b
    for b in ("architect", "computerUse", "", "CRO", "Sr. Online SM"):
        assert hp.bot_lane(b) is None
        ok, why, _ = hp.reserve_slot("x-" + b, b, now=NOW)
        assert not ok and "unknown sender" in why
    ok, why, _ = hp.reserve_slot("x1", "Export", "DOMESTIC", now=NOW)
    assert not ok and "belongs to lane EXPORT" in why


def test_domestic_lane_cap_20(led):
    led["server"](15); led["box"]("HoReCa", 4)
    assert hp.domestic_count(NOW) == 19 and hp.daily_cap_ok(NOW)[0]
    ok, _, _ = hp.reserve_slot("r1", "B-B OUTREACH", now=NOW); assert ok
    ok, why, _ = hp.reserve_slot("r2", "Distributor Hunter", now=NOW)
    assert not ok and "domestic lane cap 20" in why
    assert not hp.daily_cap_ok(NOW)[0]
    # export lane still open inside the 30
    ok, _, _ = hp.reserve_slot("e1", "Export", now=NOW); assert ok


def test_export_lane_cap_10(led):
    led["box"]("Export", 9)
    ok, _, _ = hp.reserve_slot("e1", "Vrini", now=NOW); assert ok
    ok, why, _ = hp.reserve_slot("e2", "Export", now=NOW)
    assert not ok and "export lane cap 10" in why
    assert hp.daily_cap_ok(NOW)[0]  # server (domestic) unaffected by export use


def test_total_cap_30(led):
    led["server"](20); led["box"]("Export", 10)
    assert hp.daily_count(NOW) == 30
    ok, why = hp.daily_cap_ok(NOW)
    assert not ok and "30" in why
    for b in ("Export", "HoReCa"):
        ok, why, _ = hp.reserve_slot("t" + b, b, now=NOW)
        assert not ok


def test_env_can_lower_domestic_never_raise(led, monkeypatch):
    monkeypatch.setenv("EMAIL_DAILY_CAP", "25")
    assert hp.domestic_cap(NOW) == 20          # pre-29 Nov 20/10 split
    assert hp.domestic_cap(TUE_DEC) == 25      # 29 Nov+ domestic day 30, lowered by env
    monkeypatch.setenv("EMAIL_DAILY_CAP", "12")
    assert hp.domestic_cap(NOW) == 12 and hp.domestic_cap(TUE_DEC) == 12
    assert hp.domestic_cap(FRI_DEC) == 0


TUE_DEC = 1796115600.0  # 2026-12-01 09:00 UTC = 14:30 IST (Tue)
FRI_DEC = TUE_DEC + 3 * 86400  # 2026-12-04 14:30 IST (Fri)


def test_day_split_from_29_nov(led, monkeypatch):
    """28 Nov 2026 2:02 PM IST (Hiten via Vrini): from 29 Nov, Mon-Thu & Sat Domestic 30 /
    Export 0, Friday Export 30 / Domestic 0; a genuine reply skips the lane-day pause."""
    monkeypatch.setenv("EMAIL_DAILY_CAP", "30")
    assert hp.lane_caps(TUE_DEC) == {"DOMESTIC": 30, "EXPORT": 0}
    assert hp.lane_caps(FRI_DEC) == {"DOMESTIC": 0, "EXPORT": 30}
    assert hp.lane_caps(TUE_DEC + 4 * 86400) == {"DOMESTIC": 30, "EXPORT": 0}   # Sat
    ok, why, _ = hp.reserve_slot("t-e1", "Export", now=TUE_DEC)
    assert not ok and "export sends only on Friday" in why
    assert hp.reserve_slot("t-d1", "HoReCa", now=TUE_DEC)[0]
    ok, why, _ = hp.reserve_slot("f-d1", "HoReCa", now=FRI_DEC)
    assert not ok and "domestic paused on Friday" in why
    assert hp.reserve_slot("f-e1", "Vrini", now=FRI_DEC)[0]
    assert hp.reserve_slot("f-r1", "HoReCa", now=FRI_DEC, kind="reply")[0]


def test_release_on_failure_frees_slot(led):
    led["box"]("Export", 9)
    ok, _, _ = hp.reserve_slot("e1", "Export", now=NOW); assert ok
    assert not hp.reserve_slot("e2", "Export", now=NOW)[0]
    assert hp.release_slot("e1", now=NOW) == "RELEASED"
    assert hp.reserve_slot("e2", "Export", now=NOW)[0]


def test_commit_turns_reservation_into_send_and_release_is_noop(led):
    ok, _, _ = hp.reserve_slot("c1", "HoReCa", now=NOW); assert ok
    assert hp.reserved_counts(NOW)["DOMESTIC"] == 1 and hp.box_sent_today(NOW) == 0
    assert hp.commit_box_send("c1", "2026-11-17 14:30:00", "HoReCa", "h") == "OK"
    assert hp.reserved_counts(NOW)["DOMESTIC"] == 0 and hp.box_sent_today(NOW) == 1
    assert hp.release_slot("c1", now=NOW) == "COMMITTED"
    assert hp.box_sent_today(NOW) == 1
    assert hp.commit_box_send("c1", "2026-11-17 14:30:00", "HoReCa", "h") == "DUP"


def test_reservation_expires(led):
    led["box"]("Export", 9)
    ok, _, _ = hp.reserve_slot("e1", "Export", ttl=60, now=NOW); assert ok
    assert not hp.reserve_slot("e2", "Export", now=NOW + 30)[0]
    assert hp.reserve_slot("e2", "Export", now=NOW + 61)[0]


def test_rereserve_same_id_does_not_double_count(led):
    led["box"]("Export", 9)
    assert hp.reserve_slot("e1", "Export", now=NOW)[0]
    ok, why, _ = hp.reserve_slot("e1", "Export", now=NOW)
    assert ok and why == "REFRESHED"
    assert hp.reserved_counts(NOW)["EXPORT"] == 1


def test_counters_reset_per_ist_day(led):
    led["server"](20); led["box"]("Export", 10)
    assert not hp.daily_cap_ok(NOW)[0]
    nxt = NOW + 86400
    assert hp.daily_count(nxt) == 0 and hp.daily_cap_ok(nxt)[0]


def test_server_slot_reserve_and_release(led):
    led["server"](19)
    ok, _ = hp.reserve_server_slot(now=NOW); assert ok
    # the server's own reservation blocks the box from taking the same last slot
    ok, why, _ = hp.reserve_slot("b1", "HoReCa", now=NOW)
    assert not ok and "domestic lane cap 20" in why
    hp.release_server_slot(now=NOW)
    assert hp.reserve_slot("b1", "HoReCa", now=NOW)[0]


def _worker(args):
    path, daily, rid, bot = args
    os.environ["EMAIL_BOX_LEDGER_FILE"] = path
    os.environ["EMAIL_DAILY_STATE_FILE"] = daily
    os.environ["EMAIL_DAILY_CAP"] = "20"
    os.environ.pop("EMAIL_DAILY_DB_FILE", None)
    from app.services import human_pace as h
    return h.reserve_slot(rid, bot, now=NOW)[0]


@pytest.mark.parametrize("bot,pre,free", [("HoReCa", 18, 2), ("Export", 9, 1)])
def test_concurrent_reservations_at_cap_boundary(led, tmp_path, bot, pre, free):
    if bot == "Export":
        led["box"]("Export", pre)
    else:
        led["server"](pre)
    ctx = mp.get_context("fork")
    with ctx.Pool(12) as pool:
        res = pool.map(_worker, [(str(led["path"]), os.environ["EMAIL_DAILY_STATE_FILE"], f"c{i}", bot) for i in range(24)])
    assert sum(res) == free
    lane = "EXPORT" if bot == "Export" else "DOMESTIC"
    assert hp.reserved_counts(NOW)[lane] == free


def test_export_lane_effective_cap_follows_day_split():
    """1 Dec 2026 9:02 PM IST (Hiten "Yes align"): export_lane.effective_cap uses today's
    EXPORT lane cap (Fri 30 / otherwise 0 from 29 Nov; pre-split 10), never above 30."""
    from app.services import export_lane
    assert export_lane.effective_cap(30, now=NOW) == 10
    assert export_lane.effective_cap(6, now=NOW) == 6
    assert export_lane.effective_cap(30, now=TUE_DEC) == 0
    assert export_lane.effective_cap(30, now=FRI_DEC) == 30
    assert export_lane.effective_cap(20, now=FRI_DEC) == 20
    assert export_lane.effective_cap(40, now=FRI_DEC) == 30
    assert export_lane.effective_cap(0, now=FRI_DEC) == 0
    assert export_lane.effective_cap(30, now=TUE_DEC + 4 * 86400) == 0  # Sat
