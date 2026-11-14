"""Outreach window compliance (14 Nov 2026).

Mandated control: Asia/Kolkata, Monday-Saturday, 09:30-18:30. Sunday closed.
The code previously allowed email until 19:00 and WhatsApp until 20:00, which
is more permissive than the control, so this pins the boundary.
"""
from datetime import datetime
from zoneinfo import ZoneInfo

from app.services import auto_send, whatsapp_pacer

IST = ZoneInfo("Asia/Kolkata")


def at(y, m, d, hh, mm):
    return datetime(y, m, d, hh, mm, tzinfo=IST)


def test_email_window_is_open_at_start():
    assert auto_send.in_window(at(2026, 11, 16, 9, 30)) is True   # Monday


def test_email_window_closed_before_start():
    assert auto_send.in_window(at(2026, 11, 16, 9, 29)) is False


def test_email_window_closed_at_1830():
    assert auto_send.in_window(at(2026, 11, 16, 18, 29)) is True
    assert auto_send.in_window(at(2026, 11, 16, 18, 30)) is False


def test_email_window_closed_on_sunday():
    assert auto_send.in_window(at(2026, 11, 15, 12, 0)) is False  # Sunday


def test_whatsapp_window_matches_the_same_control():
    assert whatsapp_pacer.in_hours(at(2026, 11, 16, 9, 30)) is True
    assert whatsapp_pacer.in_hours(at(2026, 11, 16, 18, 29)) is True
    assert whatsapp_pacer.in_hours(at(2026, 11, 16, 18, 30)) is False
    assert whatsapp_pacer.in_hours(at(2026, 11, 16, 19, 45)) is False
    assert whatsapp_pacer.in_hours(at(2026, 11, 15, 12, 0)) is False
