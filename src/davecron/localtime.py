"""The computer's own time zone as a tzinfo, on any platform."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone, tzinfo


class LocalTimezone(tzinfo):
    """Follows the operating system's daylight saving rules.

    ``datetime.astimezone()`` alone gives a fixed offset, which is wrong as
    soon as a schedule crosses a clock change.
    """

    def utcoffset(self, dt: datetime | None) -> timedelta | None:
        return None if dt is None else dt.replace(tzinfo=None).astimezone().utcoffset()

    def dst(self, dt: datetime | None) -> timedelta | None:
        return None

    def tzname(self, dt: datetime | None) -> str | None:
        return None if dt is None else dt.replace(tzinfo=None).astimezone().tzname()

    def fromutc(self, dt: datetime) -> datetime:
        local = dt.replace(tzinfo=timezone.utc).astimezone()
        wall = local.replace(tzinfo=self, fold=0)
        if wall.utcoffset() != local.utcoffset():
            wall = wall.replace(fold=1)
        return wall

    def __repr__(self) -> str:
        return "LocalTimezone()"


LOCAL = LocalTimezone()
