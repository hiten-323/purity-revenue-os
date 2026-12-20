"""1 Dec 2026: PR #50 port checks (offline, no DB writes outside an in-memory session)."""
from types import SimpleNamespace as NS
from app.services import opportunity_intelligence as oi


def test_commercial_rank_prefers_final_score():
    assert oi.commercial_rank(NS(final_score=90)) == 90


def test_commercial_rank_never_raises():
    assert isinstance(oi.commercial_rank(NS(final_score=0)), int)


def test_repeat_trade_table_covers_core_buyers():
    for k in ("distributor", "wholesaler", "supermarket", "horeca", "corporate_gifting"):
        assert oi._REPEAT_TRADE[k] > 0


def test_no_kilogram_minimum_penalty_in_source():
    import inspect
    src = inspect.getsource(oi)
    assert "kg minimum" not in src and "MIN_ORDER_KG" not in src


def test_learning_loop_writes_reply_rate_pct():
    import inspect
    from app.services.outreach_intelligence import learning_loop as ll
    src = inspect.getsource(ll)
    assert 'pattern_metric = "reply_rate_pct" if metric_name == "reply_rate" else metric_name' in src
