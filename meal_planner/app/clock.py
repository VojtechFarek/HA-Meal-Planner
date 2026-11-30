"""'Now' and 'today' in Home Assistant's time zone (read once from /api/config).

Until HA answers (or in dev mode) the container's local time is used.
"""

from __future__ import annotations

import logging
from datetime import date, datetime, timedelta, tzinfo
from typing import Optional

logger = logging.getLogger(__name__)


def resolve_timezone(name: Optional[str]) -> Optional[tzinfo]:
    if not name:
        return None
    try:
        from zoneinfo import ZoneInfo

        return ZoneInfo(name)
    except Exception:  # unknown name or no tz database
        logger.warning("Unknown time zone %r, using the container's local time", name)
        return None


class Clock:
    def __init__(self, tz: Optional[tzinfo] = None) -> None:
        self.tz = tz

    def now(self) -> datetime:
        return datetime.now(self.tz) if self.tz else datetime.now().astimezone()

    def today(self) -> date:
        return self.now().date()


def seconds_until(now: datetime, hour: int, minute: int) -> float:
    """Seconds from `now` to the next hour:minute in now's time zone (wall clock)."""
    target = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if target <= now:
        target += timedelta(days=1)
    return (target - now).total_seconds()
