"""Minimal iCalendar writer/reader: enough for a subscribable feed and for importing a college timetable."""
import re
from datetime import datetime, time, timedelta, timezone

from .timeutil import get_tz, next_weekday_date, parse_hhmm, to_local, to_utc_naive, utcnow


def _esc(s: str) -> str:
    return s.replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\r\n", "\\n").replace("\n", "\\n")


def _fold(line: str) -> str:
    """RFC 5545: lines are folded at 75 octets."""
    raw = line.encode()
    if len(raw) <= 75:
        return line
    out, cur = [], b""
    for ch in line:
        b = ch.encode()
        limit = 75 if not out else 74
        if len(cur) + len(b) > limit:
            out.append(cur.decode())
            cur = b""
        cur += b
    out.append(cur.decode())
    return "\r\n ".join(out)


def _utc(dt: datetime) -> str:
    return dt.strftime("%Y%m%dT%H%M%SZ")


def build_calendar(user, slots, tasks, include_revision: bool = True, blocks=()) -> str:
    tz = get_tz(user.timezone)
    now = utcnow()
    now_local = to_local(now, tz)
    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//KognitPod//Study Assistant//EN",
        "CALSCALE:GREGORIAN",
        "METHOD:PUBLISH",
        "X-WR-CALNAME:KognitPod",
        "X-PUBLISHED-TTL:PT1H",
    ]

    def event(uid, start, end, summary, description="", location="", rrule=None, alarms=()):
        lines.extend(
            [
                "BEGIN:VEVENT",
                f"UID:{uid}@kognitpod",
                f"DTSTAMP:{_utc(now)}",
                f"DTSTART:{_utc(start)}",
                f"DTEND:{_utc(end)}",
                f"SUMMARY:{_esc(summary)}",
            ]
        )
        if description:
            lines.append(f"DESCRIPTION:{_esc(description)}")
        if location:
            lines.append(f"LOCATION:{_esc(location)}")
        if rrule:
            lines.append(f"RRULE:{rrule}")
        for trigger in alarms:
            lines.extend(["BEGIN:VALARM", "ACTION:DISPLAY", f"DESCRIPTION:{_esc(summary)}", f"TRIGGER:{trigger}", "END:VALARM"])
        lines.append("END:VEVENT")

    for slot in slots:
        first = next_weekday_date(now_local, slot.weekday)
        start = to_utc_naive(datetime.combine(first, parse_hhmm(slot.start_time)), tz)
        end = to_utc_naive(datetime.combine(first, parse_hhmm(slot.end_time)), tz)
        event(f"slot-{slot.id}", start, end, slot.subject.name, slot.subject.teacher, slot.room, "FREQ=WEEKLY", ["-PT10M"])
        if include_revision:
            eve = first - timedelta(days=1)
            r_start = to_utc_naive(datetime.combine(eve, time(19, 0)), tz)
            event(
                f"revise-{slot.id}",
                r_start,
                r_start + timedelta(minutes=15),
                f"Revise {slot.subject.name} (10 min)",
                "Open KognitPod and read your pre-class brief.",
                rrule="FREQ=WEEKLY",
                alarms=["-PT0M"],
            )

    for t in tasks:
        if t.done or not t.due_at:
            continue
        event(f"task-{t.id}", t.due_at, t.due_at + timedelta(minutes=30), f"Due: {t.title}", t.evidence, alarms=["-P1D", "-PT1H"])

    for b in blocks:  # the student's own planned study time
        if b.status == "planned":
            event(f"study-{b.id}", b.start_at, b.end_at, f"Study: {b.subject.name}", b.note or "Planned in KognitPod", alarms=["-PT10M"])

    lines.append("END:VCALENDAR")
    return "\r\n".join(_fold(l) for l in lines) + "\r\n"


# ------------------------------------------------------------------ parsing
def _unfold(text: str) -> list[str]:
    out: list[str] = []
    for raw in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        if raw.startswith((" ", "\t")) and out:
            out[-1] += raw[1:]
        else:
            out.append(raw)
    return out


def _unesc(s: str) -> str:
    return s.replace("\\n", " ").replace("\\N", " ").replace("\\,", ",").replace("\\;", ";").replace("\\\\", "\\").strip()


def _parse_dt(value: str, params: str, tz) -> datetime | None:
    value = value.strip()
    try:
        if "T" not in value:
            return None  # all-day events are not classes
        if value.endswith("Z"):
            return datetime.strptime(value, "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc).astimezone(tz)
        dt = datetime.strptime(value, "%Y%m%dT%H%M%S")
        m = re.search(r"TZID=([^;:]+)", params)
        zone = get_tz(m.group(1)) if m else tz
        return dt.replace(tzinfo=zone).astimezone(tz)
    except ValueError:
        return None


def parse_ics(text: str, tz_name: str | None) -> list[dict]:
    """-> [{subject, teacher, weekday, start, end, room}] using the weekday/time of each event in the user's timezone."""
    tz = get_tz(tz_name)
    events, cur = [], None
    for line in _unfold(text):
        if line == "BEGIN:VEVENT":
            cur = {}
        elif line == "END:VEVENT" and cur is not None:
            events.append(cur)
            cur = None
        elif cur is not None and ":" in line:
            head, _, value = line.partition(":")
            name, _, params = head.partition(";")
            cur[name.upper()] = (value, params)
    slots, seen = [], set()
    for ev in events:
        if "DTSTART" not in ev or "DTEND" not in ev or "SUMMARY" not in ev:
            continue
        start = _parse_dt(*ev["DTSTART"], tz)
        end = _parse_dt(*ev["DTEND"], tz)
        if not start or not end:
            continue
        subject = _unesc(ev["SUMMARY"][0])
        key = (subject.lower(), start.weekday(), start.strftime("%H:%M"))
        if not subject or key in seen:
            continue
        seen.add(key)
        slots.append(
            {
                "subject": subject,
                "teacher": _unesc(ev["DESCRIPTION"][0])[:160] if "DESCRIPTION" in ev else "",
                "weekday": start.weekday(),
                "start": start.strftime("%H:%M"),
                "end": end.strftime("%H:%M"),
                "room": _unesc(ev["LOCATION"][0])[:80] if "LOCATION" in ev else "",
            }
        )
    return slots
