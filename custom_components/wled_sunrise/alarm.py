"""Remembers the phone's next clock alarm.

Android exposes one "next alarm" for the whole phone, and calendar reminders can take that slot ahead of
the clock alarm. A report from a clock app sets the alarm; a later report from another app means the clock
alarm is gone (it would otherwise be next); an earlier one is just masking it.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime


@dataclass
class AlarmTracker:
    packages: tuple[str, ...]
    alarm: datetime | None = None

    def observe(self, when: datetime | None, package: str | None, now: datetime) -> bool:
        """Feed one next-alarm report (`when` None = no alarm set). Returns True if the alarm changed."""
        before = self.alarm
        if when is None:
            self.alarm = None
        elif not self.packages or package is None or package in self.packages:
            self.alarm = when
        elif self.alarm is not None and when > self.alarm:
            self.alarm = None
        self.expire(now)
        return self.alarm != before

    def expire(self, now: datetime) -> bool:
        if self.alarm is not None and self.alarm <= now:
            self.alarm = None
            return True
        return False
