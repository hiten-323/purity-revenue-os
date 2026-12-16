"""Daily Sales Learning Loop (1 Dec 2026, Hiten t368u). Offline only: zero dials, zero sends."""
from __future__ import annotations

import json
import sqlite3
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.services import learning_adaptation as LA
from app.services.outreach_intelligence import daily_learning as DL

DAY = date(2026, 12, 1)  # Tuesday


def _utc(h, m=0, d=DAY):
    """IST wall clock -> naive UTC string, as the DB stores it."""
    t = datetime(d.year, d.month, d.day, h, m, tzinfo=LA.IST).astimezone(timezone.utc)
    return t.strftime("%Y-%m-%d %H:%M:%S.%f")


def _schema(c):
    c.executescript("""
    CREATE TABLE b2b_leads (id INTEGER PRIMARY KEY, email TEXT, city TEXT, division TEXT, searched_category TEXT,
      segment TEXT, lead_source TEXT, acquisition_source TEXT, status TEXT, do_not_call INTEGER,
      call_outcome_last TEXT, call_attempts INTEGER, ai_call_count INTEGER, email_sequence_stage INTEGER, outreach_stage TEXT);
    CREATE TABLE call_results (id INTEGER PRIMARY KEY, lead_id INTEGER, status TEXT, outcome TEXT, connected INTEGER,
      language TEXT, opener_variant TEXT, script_variant TEXT, business_type TEXT, city TEXT, started_at TEXT,
      created_at TEXT, rude_or_complaint INTEGER, duration_seconds INTEGER);
    CREATE TABLE workflow_events (id INTEGER PRIMARY KEY, event_type TEXT, lead_id INTEGER, occurred_at TEXT, payload TEXT);
    CREATE TABLE email_drafts (id INTEGER PRIMARY KEY, lead_id INTEGER, subject TEXT, status TEXT, sent_at TEXT, created_at TEXT);
    CREATE TABLE scheduled_callbacks (id INTEGER PRIMARY KEY, lead_id INTEGER, created_at TEXT);
    """)


@pytest.fixture
def full_day_db(tmp_path):
    p = tmp_path / "fixture.db"
    c = sqlite3.connect(p)
    _schema(c)
    lid = 0
    # 12 distributors in Abohar from IndiaMART: strong answers + positives
    for i in range(12):
        lid += 1
        c.execute("INSERT INTO b2b_leads (id,email,city,division,lead_source,status) VALUES (?,?,?,?,?,?)",
                  (lid, f"d{i}@dist{i}.in", "Abohar", "distributor", "IndiaMART", "PROSPECT"))
        c.execute("INSERT INTO call_results (lead_id,status,outcome,connected,language,opener_variant,business_type,city,started_at,created_at)"
                  " VALUES (?,?,?,?,?,?,?,?,?,?)",
                  (lid, "FINAL", "INTERESTED" if i < 6 else "CALLEE_HUNGUP", 1, "pa-IN" if i % 2 else "hi-IN",
                   "e4_micro", "distributor", "Abohar", _utc(11, i), _utc(11, i)))
    # 12 corporate offices in Delhi from Google Maps: busy / no answer
    for i in range(12):
        lid += 1
        c.execute("INSERT INTO b2b_leads (id,email,city,division,lead_source,status) VALUES (?,?,?,?,?,?)",
                  (lid, f"c{i}@corp{i}.com", "Delhi", "corporate_office", "Google Maps", "DISCOVERED"))
        c.execute("INSERT INTO call_results (lead_id,status,outcome,connected,language,opener_variant,business_type,city,started_at,created_at)"
                  " VALUES (?,?,?,?,?,?,?,?,?,?)",
                  (lid, "FINAL", "BUSY" if i % 3 else "NOT_INTERESTED", 0 if i % 3 else 1, None, "e4_micro",
                   "corporate_office", "Delhi", _utc(16, i), _utc(16, i)))
    # 3 cafes only (below min sample)
    for i in range(3):
        lid += 1
        c.execute("INSERT INTO b2b_leads (id,city,division,lead_source) VALUES (?,?,?,?)", (lid, "Fazilka", "cafe", "lead_hunt_20261201_AM"))
        c.execute("INSERT INTO call_results (lead_id,status,outcome,connected,business_type,city,started_at,created_at,opener_variant)"
                  " VALUES (?,?,?,?,?,?,?,?,?)", (lid, "FINAL", "INTERESTED", 1, "cafe", "Fazilka", _utc(12), _utc(12), "e4_micro"))
    # excluded rows: cancelled + dispatch failed
    c.execute("INSERT INTO call_results (lead_id,status,outcome,started_at,created_at) VALUES (1,'CANCELLED',NULL,?,?)", (_utc(10), _utc(10)))
    c.execute("INSERT INTO call_results (lead_id,status,outcome,started_at,created_at) VALUES (1,'FINAL','DISPATCH_FAILED',?,?)", (_utc(10), _utc(10)))
    # server email sends to the distributors, one bounce
    for i in range(6):
        c.execute("INSERT INTO email_drafts (lead_id,subject,status,sent_at,created_at) VALUES (?,?,?,?,?)",
                  (i + 1, f"Purity Beans instant coffee for Dist {i}: direct trade terms", "SENT", _utc(12, i), _utc(9)))
        c.execute("INSERT INTO workflow_events (event_type,lead_id,occurred_at,payload) VALUES ('EMAIL_SENT',?,?,'{}')", (i + 1, _utc(12, i)))
    c.execute("INSERT INTO workflow_events (event_type,lead_id,occurred_at,payload) VALUES ('EMAIL_BOUNCED',1,?,'{}')", (_utc(13),))
    c.execute("INSERT INTO email_drafts (lead_id,subject,status,created_at) VALUES (2,'x','HELD_FOR_HITEN',?)", (_utc(9),))
    c.execute("INSERT INTO scheduled_callbacks (lead_id,created_at) VALUES (3,?)", (_utc(11, 30),))
    c.commit()
    yield c
    c.close()


def _box():
    sends = []
    for i in range(8):
        sends.append({"ts_ist": f"2026-12-01 12:{10 + i}:00", "bot": "B-B OUTREACH", "to": f"x{i}@shop{i}.in",
                      "subject": f"Coffee for Shop {i}'s opening: 25% trade + 5% cash discount", "kind": "cold",
                      "outcome": {"replied": i < 3, "positive": i == 0, "bounced": False, "opt_out": False},
                      "source_host": "www.linkedin.com"})
    for i in range(6):
        sends.append({"ts_ist": f"2026-12-01 14:{10 + i}:00", "bot": "B-B OUTREACH", "to": f"y{i}@mart{i}.in",
                      "subject": f"Purity Beans instant coffee for Mart {i}'s shelves: direct trade", "kind": "cold",
                      "outcome": {"replied": False, "positive": False, "bounced": i < 3, "opt_out": False},
                      "source_host": "mart.in"})
    sends.append({"ts_ist": "2026-12-01 18:22:46", "bot": "Distributor Hunter", "to": "z@z.in",
                  "subject": "Re: Brand enquiry", "kind": "reply", "outcome": {}})
    return {"generated_at_ist": "2026-12-01 19:45:00", "email_sends": sends,
            "approvals": [{"ts_ist": "2026-12-01 16:51:41", "event": "approve", "status": "approved"},
                          {"ts_ist": "2026-12-01 11:00:00", "event": "submit", "status": "queued", "bot": "B-B Conversion"},
                          {"ts_ist": "2026-12-01 11:01:00", "event": "submit", "status": "queued", "bot": "B-B Conversion"}],
            "portal_leads": []}


@pytest.fixture
def adaptation_file(tmp_path, monkeypatch):
    p = tmp_path / "learning" / "next_day_adaptation.json"
    monkeypatch.setenv("NEXT_DAY_ADAPTATION_FILE", str(p))
    LA._cache.update(key=None, data=None)
    yield p
    LA._cache.update(key=None, data=None)


def _lead(**kw):
    base = dict(id=1, company="X", city="Abohar", division="distributor", searched_category=None, segment=None,
                lead_source="IndiaMART", acquisition_source=None, distance_from_origin=10.0, maps_reviews_count=10,
                qualification_notes="", coffee_buying_evidence="", company_size="", email="", call_outcome_last=None,
                last_updated=None, phone="1", whatsapp_number=None, final_score=0)
    base.update(kw)
    return SimpleNamespace(**base)


# ------------------------------------------------------------------ 1. full day -> files
def test_full_day_produces_adaptation_snapshot_and_markdown(full_day_db, tmp_path, adaptation_file):
    ad = DL.build_adaptation(full_day_db, DAY, box=_box())
    assert ad["schema"] == LA.SCHEMA and ad["for_date"] == "2026-12-02" and ad["learned_from_date"] == "2026-12-01"
    ds = ad["day_summary"]
    assert ds["calls"]["n"] == 27                      # cancelled + dispatch-failed excluded
    assert ds["calls"]["positive"] == 9 and ds["calls"]["hung_up"] == 6
    assert ds["calls"]["callbacks_requested"] == 1
    assert ds["emails_cold"]["n"] == 6 + 14 and ds["emails_cold"]["bounced"] == 1 + 3
    assert ds["email_replies_sent_by_us"] == 1
    assert ad["founder_approvals"]["today"]["approve:approved"] == 1
    assert ad["founder_approvals"]["server_drafts_held_for_hiten_now"] == 1
    bt = ad["lead_weights"]["buyer_type"]
    assert bt["distributor"]["weight"] > 1.0 > bt["corporate_office"]["weight"]
    assert ad["lead_weights"]["lead_source"]["indiamart"]["weight"] > 1.0
    assert ad["call_timing"]["best_slot_by_type"].get("distributor") in (None, "11:00-13:00")
    assert ad["call_timing"]["slot_weights"]["11:00-13:00"]["weight"] > ad["call_timing"]["slot_weights"]["15:00-17:00"]["weight"]
    assert "new_opening" in ad["email_advisor"]["prefer_angles"]
    assert "retail_shelf" in ad["email_advisor"]["deprioritize_angles"]
    assert ad["language_mix"]["today"]["pa-IN"] == 6
    assert any(p["key"] == "distributor" for p in ad["portal_hunt_brief"]["prioritize_buyer_types"])
    paths = DL.write_outputs(ad, adaptation_file.parent)
    assert Path(paths["current"]).is_file() and Path(paths["snapshot"]).name == "adaptation_20261201.json"
    md = Path(paths["markdown"]).read_text()
    assert "Portal lead-hunt brief" in md and "Hard gates" in md
    # written file is readable by the live reader
    data = LA.load(now=datetime(2026, 12, 2, 9, 0, tzinfo=LA.IST))
    assert data and data["lead_weights"]["buyer_type"]["distributor"] > 1.0


def test_previous_kept_and_rollback(full_day_db, adaptation_file):
    out = adaptation_file.parent
    a1 = DL.build_adaptation(full_day_db, DAY - timedelta(days=1), box=None)
    DL.write_outputs(a1, out)
    a2 = DL.build_adaptation(full_day_db, DAY, box=_box())
    DL.write_outputs(a2, out)
    assert json.loads((out / "previous_adaptation.json").read_text())["learned_from_date"] == "2026-11-30"
    DL.rollback(out)
    assert json.loads(adaptation_file.read_text())["learned_from_date"] == "2026-11-30"
    DL.reset(out)
    assert not adaptation_file.exists()
    assert LA.load() is None


# ------------------------------------------------------------------ 2. min-sample guard
def test_min_sample_keeps_neutral(full_day_db):
    ad = DL.build_adaptation(full_day_db, DAY, box=None)
    cafe = ad["lead_weights"]["buyer_type"]["cafe"]
    assert cafe["n"] == 3 and cafe["weight"] == 1.0          # 3/3 interested but < 5 events
    assert ad["lead_weights"]["city"]["fazilka"]["weight"] == 1.0
    w, why = DL.segment_weight(4, 4, 4, 0, 0.1, 0.2, 0.0)
    assert w == 1.0 and "neutral" in why


# ------------------------------------------------------------------ 3. bounds guard
def test_extreme_outcomes_clamped():
    assert DL.segment_weight(500, 500, 500, 0, 0.01, 0.01, 0.0)[0] == LA.WEIGHT_MAX
    assert DL.segment_weight(500, 0, 0, 500, 0.5, 0.5, 0.0)[0] == LA.WEIGHT_MIN
    for v in (10, -3, "nan", None, float("inf")):
        assert LA.WEIGHT_MIN <= LA.clamp(v) <= LA.WEIGHT_MAX


def test_reader_reclamps_tampered_file(adaptation_file):
    adaptation_file.parent.mkdir(parents=True, exist_ok=True)
    adaptation_file.write_text(json.dumps({
        "schema": LA.SCHEMA, "for_date": datetime.now(LA.IST).date().isoformat(),
        "lead_weights": {"buyer_type": {"distributor": {"weight": 50}, "cafe": {"weight": -9}}},
    }))
    assert LA.dim_weight("buyer_type", "distributor") == LA.WEIGHT_MAX
    assert LA.dim_weight("buyer_type", "cafe") == LA.WEIGHT_MIN
    assert LA.WEIGHT_MIN <= LA.lead_multiplier(_lead()) <= LA.WEIGHT_MAX


def test_validate_rejects_out_of_bounds_weight(full_day_db):
    ad = DL.build_adaptation(full_day_db, DAY, box=None)
    ad["lead_weights"]["buyer_type"]["distributor"]["weight"] = 3.0
    with pytest.raises(DL.AdaptationRejected):
        DL.validate(ad)


# ------------------------------------------------------------------ 4. hard-gate guard
def test_adaptation_can_never_touch_hard_gates(full_day_db, adaptation_file, monkeypatch):
    from app.services import hiten_approve_queue as hq, human_pace as hp, wording_gate as wg
    from app.services import founder_call_pipeline as fcp
    monkeypatch.setenv("SERVER_APPROVE_QUEUE", "1")
    before = (hq.enabled(), hp.EMAIL_DAILY_HARD_MAX, fcp.AI_CALL_MAX_ATTEMPTS_PER_DAY, os_env())
    # writer refuses any gate key
    ad = DL.build_adaptation(full_day_db, DAY, box=None)
    for k in ("SERVER_APPROVE_QUEUE", "wording_gate", "dnc", "email_daily_cap", "dials_per_lead_per_day"):
        bad = dict(ad); bad[k] = 0
        with pytest.raises(DL.AdaptationRejected):
            DL.validate(bad)
    tampered = dict(ad); tampered["hard_gates"] = {"statement": "gates relaxed"}
    with pytest.raises(DL.AdaptationRejected):
        DL.validate(tampered)
    # a hostile file on disk is read through the whitelist only
    adaptation_file.parent.mkdir(parents=True, exist_ok=True)
    hostile = dict(ad); hostile.update({"SERVER_APPROVE_QUEUE": 0, "EMAIL_DAILY_CAP": 999, "wording_gate": "off",
                                         "dnc": [], "AI_CALL_MAX_ATTEMPTS_PER_DAY": 99})
    hostile["for_date"] = datetime.now(LA.IST).date().isoformat()
    adaptation_file.write_text(json.dumps(hostile))
    data = LA.load()
    assert set(data) == {"for_date", "generated_at_ist", *LA.READ_SECTIONS}
    LA.learned_rank(_lead()); LA.lead_multiplier(_lead())
    after = (hq.enabled(), hp.EMAIL_DAILY_HARD_MAX, fcp.AI_CALL_MAX_ATTEMPTS_PER_DAY, os_env())
    assert before == after and after[0] is True and after[1] == 30 and after[2] == 2
    ok, _why = wg.check("Coffee offer", "Get a flat 30% off and a free sample today")
    assert ok is False


def os_env():
    import os
    return tuple(os.environ.get(k) for k in ("SERVER_APPROVE_QUEUE", "EMAIL_DAILY_CAP", "LANG_MIRROR", "AI_CALL_WARM_ONLY"))


def test_opener_stays_pinned_whatever_the_prior(adaptation_file):
    from app.services.call_intelligence import variants as V
    adaptation_file.parent.mkdir(parents=True, exist_ok=True)
    adaptation_file.write_text(json.dumps({"schema": LA.SCHEMA, "for_date": datetime.now(LA.IST).date().isoformat(),
                                           "call_hooks": {"opener_weights": {"e4_micro": {"weight": 0.5}, "baseline": {"weight": 1.5}}}}))
    sel = V.select_opener(lead_id=1, attempt=1, rows=[], business_type="distributor")
    assert sel["opener_variant"] == "e4_micro" and sel["learned_prior"] == 0.5


# ------------------------------------------------------------------ 5. fail-safe
@pytest.mark.parametrize("content", [None, "{not json", json.dumps({"schema": "other"}),
                                     json.dumps({"schema": LA.SCHEMA, "for_date": "2026-01-01"}),
                                     json.dumps(["list"])])
def test_missing_or_corrupt_or_stale_is_neutral(adaptation_file, content):
    from app.services import lead_ordering as lo
    from app.services import opportunity_intelligence as oi
    from app.services.call_intelligence import variants as V
    if content is not None:
        adaptation_file.parent.mkdir(parents=True, exist_ok=True)
        adaptation_file.write_text(content)
    lead = _lead()
    assert LA.load() is None
    assert LA.lead_multiplier(lead) == 1.0 and LA.learned_rank(lead, channel="call") == 0
    assert LA.sql_learned_rank_clause() is None
    assert lo.ring_category_small_key(lead)[3] == 0
    assert len(lo.ring_category_small_order_clauses()) == 6       # identical to pre-loop ORDER BY
    a = oi.assess(lead, [])
    assert "learned segment weight" not in a.reasoning
    assert V.select_opener(lead_id=1, attempt=1, rows=[], business_type=None)["learned_prior"] == 1.0
    assert LA.email_angle_advice("distributor")["source"] == "neutral"


def test_kill_switch(adaptation_file, full_day_db, monkeypatch):
    DL.write_outputs(DL.build_adaptation(full_day_db, datetime.now(LA.IST).date(), box=_box()), adaptation_file.parent)
    monkeypatch.setenv("LEARNING_ADAPTATION", "0")
    LA._cache.update(key=None, data=None)
    assert LA.load() is None


def test_default_path_disabled_under_pytest(monkeypatch):
    monkeypatch.delenv("NEXT_DAY_ADAPTATION_FILE", raising=False)
    assert LA.adaptation_path() is None


# ------------------------------------------------------------------ 6. wiring (ordering only)
def _write_weights(p, weights, best=None):
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"schema": LA.SCHEMA, "for_date": datetime.now(LA.IST).date().isoformat(),
                             "lead_weights": weights, "call_timing": {"best_slot_by_type": best or {}}}))
    LA._cache.update(key=None, data=None)


def test_learned_tiebreak_only_after_hiten_priority(adaptation_file):
    from app.services import lead_ordering as lo
    _write_weights(adaptation_file, {"buyer_type": {"distributor": {"weight": 1.4}, "corporate_office": {"weight": 0.6}},
                                     "lead_source": {"indiamart": {"weight": 1.3}}, "city": {}})
    near_corp = _lead(id=2, division="corporate_office", lead_source="Google Maps", distance_from_origin=3.0)
    far_dist = _lead(id=3, division="distributor", distance_from_origin=80.0)
    same_ring_dist = _lead(id=4, division="distributor", distance_from_origin=4.0)
    assert LA.learned_rank(same_ring_dist) == -2 and LA.learned_rank(near_corp) == 1
    order = sorted([far_dist, near_corp, same_ring_dist], key=lo.ring_category_small_key)
    assert order[-1].id == 3            # ring still wins: the far distributor stays last
    k_corp, k_dist = lo.ring_category_small_key(near_corp), lo.ring_category_small_key(same_ring_dist)
    if k_corp[:3] == k_dist[:3]:
        assert order[0].id == 4         # same ring/category/new-small -> learned weight breaks the tie


def test_call_channel_best_slot(adaptation_file):
    _write_weights(adaptation_file, {"buyer_type": {}, "lead_source": {}, "city": {}}, best={"distributor": "11:00-13:00"})
    lead = _lead(lead_source="x")
    at_11 = datetime(2026, 12, 2, 11, 30, tzinfo=LA.IST).astimezone(timezone.utc).replace(tzinfo=None)
    at_16 = datetime(2026, 12, 2, 16, 30, tzinfo=LA.IST).astimezone(timezone.utc).replace(tzinfo=None)
    assert LA.learned_rank(lead, now_utc=at_11, channel="call") == -1
    assert LA.learned_rank(lead, now_utc=at_16, channel="call") == 0
    assert LA.learned_rank(lead, now_utc=at_11) == 0      # email path ignores call slots


def test_sql_clause_orders_real_query(adaptation_file):
    from sqlalchemy.orm import sessionmaker
    from conftest import memory_engine
    from app.database.database import Base
    from app.models.models import B2BLead
    from app.services import lead_ordering as lo
    eng = memory_engine(); Base.metadata.create_all(bind=eng)
    s = sessionmaker(bind=eng)()
    s.add_all([B2BLead(id=11, company="Corp", division="corporate_office", lead_source="Google Maps", city="Abohar", distance_from_origin=3.0, maps_reviews_count=5),
               B2BLead(id=12, company="Dist", division="corporate_office", lead_source="IndiaMART", city="Abohar", distance_from_origin=3.0, maps_reviews_count=5)])
    s.commit()
    neutral = [l.id for l in s.query(B2BLead).order_by(*lo.ring_category_small_order_clauses(), B2BLead.id.asc())]
    assert neutral == [11, 12]
    _write_weights(adaptation_file, {"buyer_type": {}, "city": {}, "lead_source": {"indiamart": {"weight": 1.3}}})
    clauses = lo.ring_category_small_order_clauses()
    assert len(clauses) == 7
    learned = [l.id for l in s.query(B2BLead).order_by(*clauses, B2BLead.id.asc())]
    assert learned == [12, 11]
    assert s.query(B2BLead).count() == 2       # ordering only: no lead added or removed
    s.close()


def test_opportunity_score_bounded(adaptation_file):
    from app.services import opportunity_intelligence as oi
    lead = _lead()
    base = oi.assess(lead, []).opportunity_score
    _write_weights(adaptation_file, {"buyer_type": {"distributor": {"weight": 1.5}}, "lead_source": {"indiamart": {"weight": 1.5}}, "city": {"abohar": {"weight": 1.5}}})
    a = oi.assess(lead, [])
    assert a.opportunity_score <= min(100, round(base * 1.5) + 1)
    assert a.classification == oi.assess(lead, []).classification
    assert "learned segment weight 1.50x" in a.reasoning


def test_box_only_inputs_and_no_box(full_day_db):
    with_box = DL.build_adaptation(full_day_db, DAY, box=_box())
    no_box = DL.build_adaptation(full_day_db, DAY, box=None)
    assert with_box["day_summary"]["emails_cold"]["by_origin"] == {"server": 6, "box": 14}
    assert any("box activity file not supplied" in g for g in no_box["data_gaps"])
    assert with_box["lead_weights"]["lead_source"]["linkedin"]["n"] == 8


def test_saturday_learning_applies_monday():
    assert DL.next_sending_day(date(2026, 12, 5)) == date(2026, 12, 7)
    assert DL.next_sending_day(date(2026, 12, 3)) == date(2026, 12, 4)


def test_subject_angles():
    assert DL.subject_angle("Coffee for RUH Lounge's opening: 25% trade + 5% cash discount") == "new_opening"
    assert DL.subject_angle("Purity Beans instant coffee for Jain Supermart's shelves: direct trade") == "retail_shelf"
    assert DL.subject_angle("Purity Beans instant coffee for Ramji Traders: direct trade terms") == "direct_trade_terms"
    assert DL.subject_angle("Re: Brand enquiry") == "reply"


def test_cli_dry_run_writes_nothing(full_day_db, tmp_path, capsys):
    import importlib.util
    spec = importlib.util.spec_from_file_location("rdl", Path(__file__).resolve().parents[1] / "scripts" / "run_daily_learning_loop.py")
    m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
    dbp = tmp_path / "fixture.db"
    out = tmp_path / "out"
    assert m.main(["--date", "2026-12-01", "--db", str(dbp), "--out-dir", str(out), "--dry-run"]) == 0
    assert not out.exists()
    assert "Daily Sales Learning Loop" in capsys.readouterr().out
    assert m.main(["--date", "2026-12-01", "--db", str(dbp), "--out-dir", str(out)]) == 0
    assert (out / "next_day_adaptation.json").is_file() and (out / "snapshots" / "adaptation_20261201.json").is_file()


def test_redials_of_few_leads_stay_neutral():
    ev = [{"uid": "L1" if i % 2 else "L2", "pos": 1, "eng": 1, "neg": 0, "k": "rfq"} for i in range(12)]
    ev += [{"uid": f"L{100 + i}", "pos": 0, "eng": 0, "neg": 0, "k": "maps"} for i in range(60)]
    sec = DL.grouped_weights(ev, "k")
    assert sec["rfq"]["n"] == 12 and sec["rfq"]["distinct_leads"] == 2 and sec["rfq"]["weight"] == 1.0
