from datetime import datetime

from app.services.business_hours import IST
from app.services.send_queue import _email_window_hold_reason, _send_result_bucket


def test_send_queue_is_held_on_sunday(monkeypatch):
    monkeypatch.setenv("EMAIL_ALLOW_SUNDAY", "0")
    sunday = datetime(2026, 12, 6, 11, 0, tzinfo=IST)
    assert "Sunday" in _email_window_hold_reason(sunday)


def test_send_queue_observes_email_hours_not_shared_later_cutoff(monkeypatch):
    monkeypatch.setenv("EMAIL_ALLOW_SUNDAY", "0")
    saturday_morning = datetime(2026, 12, 5, 9, 0, tzinfo=IST)
    saturday_open = datetime(2026, 12, 5, 10, 0, tzinfo=IST)
    saturday_evening = datetime(2026, 12, 5, 19, 0, tzinfo=IST)
    assert _email_window_hold_reason(saturday_morning).startswith("HELD:")
    assert _email_window_hold_reason(saturday_open) == ""
    assert _email_window_hold_reason(saturday_evening).startswith("HELD:")


def test_send_queue_separates_hold_block_and_transport_failure():
    assert _send_result_bucket("HELD: outside email hours") == "held"
    assert _send_result_bucket("BLOCKED: invalid address") == "blocked"
    assert _send_result_bucket("SMTPAuthenticationError") == "failed"
