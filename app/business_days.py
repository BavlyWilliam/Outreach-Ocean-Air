"""Business days for the follow-up: Monday to Friday, except the fixed public holidays on which most of
our partners' offices (Spain, Italy, Brazil, the UAE) are closed. Days are counted in UTC."""
from __future__ import annotations

from datetime import date, datetime, timedelta

ISO = "%Y-%m-%dT%H:%M:%SZ"
# (month, day): New Year, Epiphany, Labour Day, Christmas, St Stephen's Day.
HOLIDAYS = {(1, 1), (1, 6), (5, 1), (12, 25), (12, 26)}


def is_business_day(day: date) -> bool:
    return day.weekday() < 5 and (day.month, day.day) not in HOLIDAYS


def add_business_days(moment: str, days: int) -> str:
    """The same time of day, `days` business days after `moment` (both like '2026-12-22T10:00:00Z')."""
    at = datetime.strptime(moment, ISO)
    while days > 0:
        at += timedelta(days=1)
        if is_business_day(at.date()):
            days -= 1
    return at.strftime(ISO)
