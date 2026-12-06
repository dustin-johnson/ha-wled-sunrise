from datetime import datetime, timedelta, timezone

from wled_sunrise.alarm import AlarmTracker

CLOCK = "com.google.android.deskclock"
CALENDAR = "com.google.android.calendar"
NOW = datetime(2026, 1, 5, 22, 0, tzinfo=timezone.utc)
ALARM = NOW + timedelta(hours=8)


def tracker():
    t = AlarmTracker((CLOCK,))
    assert t.observe(ALARM, CLOCK, NOW)
    return t


def test_clock_sets():
    assert tracker().alarm == ALARM


def test_earlier_reminder_masks_but_keeps():
    t = tracker()
    assert not t.observe(ALARM - timedelta(hours=1), CALENDAR, NOW)
    assert t.alarm == ALARM


def test_later_reminder_means_alarm_was_cancelled():
    t = tracker()
    assert t.observe(ALARM + timedelta(hours=1), CALENDAR, NOW)
    assert t.alarm is None


def test_reminder_alone_is_ignored():
    t = AlarmTracker((CLOCK,))
    assert not t.observe(ALARM, CALENDAR, NOW)
    assert t.alarm is None


def test_no_alarm_clears():
    t = tracker()
    assert t.observe(None, None, NOW)
    assert t.alarm is None


def test_passed_alarm_expires():
    t = tracker()
    assert t.expire(ALARM)
    assert t.alarm is None
    assert not t.observe(NOW - timedelta(minutes=1), CLOCK, NOW)


def test_unknown_package_or_no_list_counts_as_clock():
    assert AlarmTracker((CLOCK,)).observe(ALARM, None, NOW)
    assert AlarmTracker(()).observe(ALARM, CALENDAR, NOW)
