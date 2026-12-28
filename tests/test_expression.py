from datetime import datetime, timedelta, timezone
from itertools import islice
from zoneinfo import ZoneInfo

import pytest

from davecron import CronError, CronExpression

NY = ZoneInfo("America/New_York")


def nxt(expr, *when):
    return CronExpression(expr).next_after(datetime(*when))


@pytest.mark.parametrize("expr,when,expected", [
    ("* * * * *", (2026, 1, 1, 0, 0), (2026, 1, 1, 0, 1)),
    ("* * * * *", (2026, 1, 1, 0, 0, 59), (2026, 1, 1, 0, 1)),
    ("*/15 * * * *", (2026, 1, 1, 0, 50), (2026, 1, 1, 1, 0)),
    ("5-59/15 * * * *", (2026, 1, 1, 0, 6), (2026, 1, 1, 0, 20)),
    ("0 9 * * mon-fri", (2026, 1, 2, 9, 0), (2026, 1, 5, 9, 0)),
    ("0 0 * * 7", (2026, 1, 1, 0, 0), (2026, 1, 4, 0, 0)),
    ("0 0 * * sat-sun", (2026, 1, 3, 0, 0), (2026, 1, 4, 0, 0)),
    ("0 0 31 * *", (2026, 1, 31, 0, 0), (2026, 3, 31, 0, 0)),
    ("0 0 29 2 *", (2096, 3, 1), (2104, 2, 29)),
    ("@yearly", (2026, 1, 1), (2027, 1, 1)),
    ("59 23 31 dec *", (2026, 12, 31, 23, 59), (2027, 12, 31, 23, 59)),
    # Both day fields restricted: either may match. Jan 2 is a Friday.
    ("0 0 13 * fri", (2026, 1, 9), (2026, 1, 13)),
    ("0 0 13 * fri", (2026, 1, 13), (2026, 1, 16)),
])
def test_next(expr, when, expected):
    assert nxt(expr, *when) == datetime(*expected)


@pytest.mark.parametrize("expr", [
    "", "* * * *", "* * * * * *", "60 * * * *", "* 24 * * *", "* * 0 * *", "* * * 13 *",
    "* * * * 8", "*/0 * * * *", "*/x * * * *", "5/15 * * * *", "10-5 * * * *", "a * * * *",
    "1,,2 * * * *", "-1 * * * *", "@never", "0 0 30 2 *", "0 0 31 4,6 *", "\u0665 * * * *",
])
def test_invalid(expr):
    with pytest.raises(CronError):
        CronExpression(expr)


@pytest.mark.parametrize("expr", ["*/7 * * * *", "0 */5 * * *", "3,50 4 */9 * 1", "0 0 13 * 5"])
def test_next_agrees_with_matches(expr):
    cron, now = CronExpression(expr), datetime(2026, 2, 25, 3, 3)
    end = now + timedelta(days=60)
    brute, t = [], now
    while t < end:
        t += timedelta(minutes=1)
        if cron.matches(t):
            brute.append(t)
    assert list(islice(cron.upcoming(now), len(brute))) == brute


def runs(expr, start, count):
    start = start.replace(tzinfo=NY)
    return [t.astimezone(timezone.utc).strftime("%d %H:%M")
            for t in islice(CronExpression(expr).upcoming(start), count)]


def test_spring_forward():
    # Mar 8 2026: 02:00 EST (07:00 UTC) becomes 03:00 EDT.
    assert runs("30 2 * * *", datetime(2026, 3, 7, 12), 2) == ["08 07:30", "09 06:30"]
    assert runs("10,30 2 * * *", datetime(2026, 3, 7, 12), 3) == [
        "08 07:10", "08 07:30", "09 06:10"]
    assert runs("30 * * * *", datetime(2026, 3, 8, 0, 45), 3) == [
        "08 06:30", "08 07:30", "08 08:30"]


def test_fall_back():
    # Nov 1 2026: 02:00 EDT (06:00 UTC) becomes 01:00 EST.
    assert runs("30 1 * * *", datetime(2026, 10, 31, 12), 2) == ["01 05:30", "02 06:30"]
    assert runs("*/30 * * * *", datetime(2026, 11, 1, 0, 30), 6) == [
        "01 05:00", "01 05:30", "01 06:00", "01 06:30", "01 07:00", "01 07:30"]
    # Far ahead of the change, both 01:00 and the repeated 01:00 are found.
    assert runs("*/30 1 1 11 *", datetime(2026, 2, 1), 4) == [
        "01 05:00", "01 05:30", "01 06:00", "01 06:30"]
