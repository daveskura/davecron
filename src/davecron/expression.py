"""Parsing cron expressions and working out when they next fire."""

from __future__ import annotations

import calendar
from collections.abc import Iterator
from datetime import date, datetime, timedelta, timezone

MACROS = {
    "@yearly": "0 0 1 1 *",
    "@annually": "0 0 1 1 *",
    "@monthly": "0 0 1 * *",
    "@weekly": "0 0 * * 0",
    "@daily": "0 0 * * *",
    "@midnight": "0 0 * * *",
    "@hourly": "0 * * * *",
}

_MONTHS = {name.lower(): i for i, name in enumerate(
    "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split(), start=1)}
_WEEKDAYS = {name.lower(): i for i, name in enumerate(
    "Sun Mon Tue Wed Thu Fri Sat".split())}
_MONTH_DAYS = (31, 29, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31)

# Feb 29 on a given weekday can be 40 years away, across a skipped leap year.
_SEARCH_YEARS = 41
# No daylight saving change is longer than this.
_DST_WINDOW = timedelta(hours=3)


class CronError(ValueError):
    """An invalid cron expression or crontab."""


def _number(text: str, names: dict[str, int], low: int, high: int, field: str) -> int:
    value = names.get(text.lower())
    if value is None:
        if not (text.isascii() and text.isdigit()):
            raise CronError(f"{field}: {text!r} is not a valid value")
        value = int(text)
    if not low <= value <= high:
        raise CronError(f"{field}: {text} is outside {low}-{high}")
    return value


def _parse_field(
    text: str, field: str, low: int, high: int, names: dict[str, int] | None = None
) -> frozenset[int]:
    names = names or {}
    values: set[int] = set()
    for part in text.split(","):
        body, slash, step_text = part.partition("/")
        step = 1
        if slash:
            if not (step_text.isascii() and step_text.isdigit()) or int(step_text) == 0:
                raise CronError(f"{field}: step in {part!r} must be a positive number")
            step = int(step_text)
        if body == "*":
            first, last = low, high
            if field == "day of week":
                last = 6  # 7 is a second name for Sunday, not an extra day
        elif "-" in body:
            start_text, _, end_text = body.partition("-")
            first = _number(start_text, names, low, high, field)
            last = _number(end_text, names, low, high, field)
            if field == "day of week" and last == 0 and first > 0:
                last = 7  # "fri-sun"
            if first > last:
                raise CronError(f"{field}: range {body!r} runs backwards")
        else:
            first = last = _number(body, names, low, high, field)
            if slash:
                raise CronError(
                    f"{field}: {part!r} needs a range before the step, "
                    f"such as {body}-{high}/{step}"
                )
        values.update(range(first, last + 1, step))
    if field == "day of week":
        values = {v % 7 for v in values}
    return frozenset(values)


class CronExpression:
    """A five-field cron expression, or a macro such as ``@daily``.

    When both day of month and day of week are restricted, a day matches if
    either does, as in standard cron.
    """

    def __init__(self, text: str) -> None:
        self.text = " ".join(text.split())
        expanded = MACROS.get(self.text.lower(), self.text)
        if expanded.startswith("@"):
            raise CronError(f"unknown schedule {self.text!r}")
        fields = expanded.split()
        if len(fields) != 5:
            raise CronError(f"expected 5 fields, got {len(fields)}: {self.text!r}")
        minute, hour, dom, month, dow = fields
        self._minutes = sorted(_parse_field(minute, "minute", 0, 59))
        self._hours = sorted(_parse_field(hour, "hour", 0, 23))
        self._doms = _parse_field(dom, "day of month", 1, 31)
        self._months = _parse_field(month, "month", 1, 12, _MONTHS)
        self._dows = _parse_field(dow, "day of week", 0, 7, _WEEKDAYS)
        self._either_day = not dom.startswith("*") and not dow.startswith("*")
        #: True for schedules like "every 10 minutes", which follow elapsed time
        #: across clock changes. Others are tied to a time of day.
        self.is_interval = minute.startswith("*") or hour.startswith("*")
        if not self._either_day and min(self._doms) > max(
            _MONTH_DAYS[m - 1] for m in self._months
        ):
            raise CronError(f"{self.text!r} never happens: no such day in that month")

    def __repr__(self) -> str:
        return f"CronExpression({self.text!r})"

    def __str__(self) -> str:
        return self.text

    def __eq__(self, other: object) -> bool:
        return isinstance(other, CronExpression) and self.text == other.text

    def __hash__(self) -> int:
        return hash(self.text)

    def _day_matches(self, day: date) -> bool:
        if day.month not in self._months:
            return False
        dom = day.day in self._doms
        dow = day.isoweekday() % 7 in self._dows
        return (dom or dow) if self._either_day else (dom and dow)

    def matches(self, when: datetime) -> bool:
        """Whether the wall-clock minute of ``when`` matches."""
        return (
            when.minute in self._minutes
            and when.hour in self._hours
            and self._day_matches(when.date())
        )

    def _wall_times(self, after: datetime) -> Iterator[datetime]:
        """Matching naive wall-clock times later than ``after``."""
        for year in range(after.year, min(after.year + _SEARCH_YEARS, 9999) + 1):
            for month in sorted(self._months):
                if (year, month) < (after.year, after.month):
                    continue
                for day in range(1, calendar.monthrange(year, month)[1] + 1):
                    current = date(year, month, day)
                    if current < after.date() or not self._day_matches(current):
                        continue
                    for hour in self._hours:
                        for minute in self._minutes:
                            candidate = datetime(year, month, day, hour, minute)
                            if candidate > after:
                                yield candidate

    def next_after(self, when: datetime) -> datetime:
        """The first time strictly later than ``when`` that this fires.

        The result has the same time zone as ``when``. With an aware datetime,
        daylight saving is handled like this:

        * Interval schedules (``*`` in minutes or hours) keep running on
          elapsed time: nothing in the skipped hour, twice in the repeated one.
        * Time-of-day schedules run exactly once. A time in the skipped hour
          runs an hour later by the clock.
        """
        tz = when.tzinfo
        wall = when.replace(tzinfo=None, fold=0)
        if tz is None:
            for candidate in self._wall_times(wall):
                return candidate
            raise CronError(f"{self.text!r} has no run after {when}")

        now = when.astimezone(timezone.utc)
        near_change = (
            len({(now + d).astimezone(tz).utcoffset()
                 for d in (-_DST_WINDOW, timedelta(0), _DST_WINDOW)}) > 1
        )
        # Next to a change, a run can be later in real time yet not later on
        # the clock, so look at every wall time on both sides.
        start = wall - _DST_WINDOW if near_change else wall
        horizon = wall + _DST_WINDOW if near_change else wall
        found: list[datetime] = []
        for candidate in self._wall_times(start):
            if found and candidate > horizon:
                break
            found += [t for t in self._instants(candidate, tz) if t > now]
            if found and not near_change:
                break
        if not found:
            raise CronError(f"{self.text!r} has no run after {when}")
        return min(found).astimezone(tz)

    def _instants(self, wall: datetime, tz: object) -> list[datetime]:
        """The moments, in UTC, at which a wall-clock time should fire."""
        first, second = (
            wall.replace(tzinfo=tz, fold=fold).astimezone(timezone.utc)  # type: ignore[arg-type]
            for fold in (0, 1)
        )
        if not self.is_interval or first == second:
            return [first]
        # In a skipped hour the two readings do not convert back to `wall`.
        exists = first.astimezone(tz).replace(tzinfo=None, fold=0) == wall  # type: ignore[arg-type]
        return [first, second] if exists else []

    def upcoming(self, when: datetime) -> Iterator[datetime]:
        """Every run after ``when``, in order."""
        while True:
            when = self.next_after(when)
            yield when
