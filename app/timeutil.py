"""All datetimes are stored as naive UTC. These helpers convert to/from a user's timezone."""
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .config import get_settings


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def get_tz(name: str | None) -> ZoneInfo:
    for candidate in (name, get_settings().default_timezone, "UTC"):
        if not candidate:
            continue
        try:
            return ZoneInfo(candidate)
        except (ZoneInfoNotFoundError, ValueError):
            continue
    return ZoneInfo("UTC")


def to_local(dt: datetime, tz: ZoneInfo) -> datetime:
    """naive UTC -> aware local"""
    return dt.replace(tzinfo=timezone.utc).astimezone(tz)


def to_utc_naive(dt: datetime, tz: ZoneInfo) -> datetime:
    """aware or naive-local -> naive UTC"""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=tz)
    return dt.astimezone(timezone.utc).replace(tzinfo=None)


def parse_due(value: str | None, tz: ZoneInfo, default_hour: int = 9) -> datetime | None:
    """Parse an ISO date/datetime coming from the LLM or a client into naive UTC."""
    if not value or not isinstance(value, str):
        return None
    value = value.strip()
    if not value or value.lower() in {"null", "none", "unknown", "n/a"}:
        return None
    try:
        if len(value) == 10:  # YYYY-MM-DD
            d = date.fromisoformat(value)
            return to_utc_naive(datetime.combine(d, time(default_hour, 0)), tz)
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return to_utc_naive(dt, tz)
    except ValueError:
        return None


def parse_hhmm(value: str) -> time:
    h, m = value.strip().split(":")[:2]
    return time(int(h), int(m))


def valid_hhmm(value: str) -> bool:
    try:
        parse_hhmm(value)
        return True
    except Exception:
        return False


def next_weekday_date(after: datetime, weekday: int) -> date:
    """First date >= after.date() with the given weekday (Mon=0)."""
    d = after.date()
    return d + timedelta(days=(weekday - d.weekday()) % 7)
