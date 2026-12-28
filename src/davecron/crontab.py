"""Reading crontab files."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import tzinfo
from pathlib import Path
from zoneinfo import ZoneInfo

from .expression import CronError, CronExpression

_ENV_LINE = re.compile(r"([A-Za-z_]\w*)\s*=\s*(.*)")


@dataclass(frozen=True)
class CrontabEntry:
    """One job line. ``schedule`` is None for ``@reboot``."""

    schedule: CronExpression | None
    command: str
    line: int
    env: Mapping[str, str] = field(default_factory=dict)
    timezone: tzinfo | None = None

    @property
    def schedule_text(self) -> str:
        return "@reboot" if self.schedule is None else str(self.schedule)


def _unquote(value: str) -> str:
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        return value[1:-1]
    return value


def _parse_job(line: str) -> tuple[CronExpression | None, str]:
    count = 1 if line.startswith("@") else 5
    parts = line.split(None, count)
    if len(parts) <= count:
        raise CronError(f"expected {count} schedule field{'s' * (count > 1)} and a command")
    if parts[0].lower() == "@reboot":
        return None, parts[-1]
    return CronExpression(" ".join(parts[:count])), parts[-1]


def parse_crontab(text: str, source: str = "crontab") -> list[CrontabEntry]:
    """Parse crontab text, reporting every bad line in one CronError."""
    entries: list[CrontabEntry] = []
    errors: list[str] = []
    env: dict[str, str] = {}
    zone: tzinfo | None = None
    for number, raw in enumerate(text.splitlines(), start=1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        try:
            if match := _ENV_LINE.fullmatch(line):
                name, value = match[1], _unquote(match[2])
                if name == "CRON_TZ":
                    try:
                        zone = ZoneInfo(value) if value else None
                    except (OSError, ValueError, LookupError):
                        raise CronError(f"unknown time zone {value!r}") from None
                else:
                    env[name] = value
                continue
            schedule, command = _parse_job(line)
            entries.append(CrontabEntry(schedule, command, number, dict(env), zone))
        except CronError as error:
            errors.append(f"{source}:{number}: {error}")
    if errors:
        raise CronError("\n".join(errors))
    return entries


def load_crontab(path: str | Path) -> list[CrontabEntry]:
    """Read and parse a UTF-8 crontab file."""
    try:
        text = Path(path).read_text(encoding="utf-8-sig")  # Notepad may add a BOM
    except UnicodeDecodeError:
        raise CronError(f"{path}: not a UTF-8 text file") from None
    return parse_crontab(text, str(path))
