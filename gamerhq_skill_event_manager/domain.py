"""Persistent Event configuration, independent of delivery platform and storage."""
from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .application_policy import APPLICATION_REQUIRED, DIRECT_JOIN, questions

DAY_NAMES = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")


def local_instant(day: date, wall: time, zone: str) -> datetime:
    """First fold for overlaps; first valid minute after a DST gap.

    The configured wall time remains unchanged for subsequent dates. Handle
    calendar-date skips (e.g. Pacific/Apia) without two occurrences at one instant.
    """
    tz = ZoneInfo(zone)
    naive = datetime.combine(day, wall)
    for minute in range(1441):
        shifted = naive + timedelta(minutes=minute)
        candidate = shifted.replace(tzinfo=tz, fold=0)
        if candidate.astimezone(timezone.utc).astimezone(tz).replace(tzinfo=None) == shifted:
            return candidate
    raise ValueError("Unable to resolve local time.")


def integer(value, name, minimum, maximum):
    if type(value) is not int or not minimum <= value <= maximum:
        raise ValueError(f"{name} must be an integer between {minimum} and {maximum}.")
    return value


def member_ids(values):
    if not isinstance(values, (list, tuple)) or len(values) > 500:
        raise ValueError("Membership must contain at most 500 IDs.")
    if any(not isinstance(v, str) or not v.isascii() or not v.isdigit() or not 0 < int(v) < 2**64 for v in values):
        raise ValueError("Member IDs must be positive decimal strings.")
    return sorted(set(values))


@dataclass(frozen=True)
class EventConfig:
    name: str
    kind: str
    startDate: str
    localTime: str
    timezone: str
    weekdays: tuple[int, ...] = ()
    description: str = ""
    game: str = ""
    visibility: str = "private"
    maxPlayers: int = 5
    durationMinutes: int = 120
    autoEnroll: bool = False
    voiceEnabled: bool = False
    chatEnabled: bool = True
    voiceLeadMinutes: int = 15
    remindersEnabled: bool | None = None
    voiceOpenLeadMinutes: int | None = None
    participationMode: str = DIRECT_JOIN
    applicationQuestions: tuple[dict, ...] = ()
    lastDate: str = ""

    @classmethod
    def parse(cls, payload):
        fields = cls.__dataclass_fields__
        unknown = set(payload) - set(fields)
        if unknown:
            raise ValueError("Unknown event configuration field.")
        values = dict(payload)
        if not isinstance(values.get("weekdays", []), (list, tuple)):
            raise ValueError("Select weekdays from Monday through Sunday.")
        days = values.get("weekdays", [])
        if any(type(day) is not int or not 0 <= day <= 6 for day in days):
            raise ValueError("Weekdays must be integers from 0 through 6.")
        values["weekdays"] = tuple(sorted(set(days)))
        values["applicationQuestions"] = tuple(questions(values.get("applicationQuestions", [])))
        try:
            event = cls(**values)
        except TypeError as exc:
            raise ValueError("Missing event configuration.") from exc
        for name, maximum in (("name", 100), ("description", 4000), ("game", 100)):
            value = getattr(event, name)
            if not isinstance(value, str) or len(value) > maximum or (name == "name" and not value.strip()):
                raise ValueError(f"Invalid {name}.")
        if event.kind not in ("once", "recurring"):
            raise ValueError("Choose One-time Event or Recurring Event.")
        if event.kind == "recurring" and not event.weekdays:
            raise ValueError("Choose at least one weekday.")
        if event.kind == "once" and event.weekdays:
            raise ValueError("One-time events cannot select recurring weekdays.")
        try:
            ZoneInfo(event.timezone)
            day = date.fromisoformat(event.startDate)
            wall = time.fromisoformat(event.localTime)
            if day.isoformat() != event.startDate or wall.tzinfo or wall.second or wall.microsecond or len(event.localTime) != 5:
                raise ValueError("Use YYYY-MM-DD and HH:MM local time.")
        except (TypeError, ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError("Use a valid date, HH:MM local time and IANA timezone.") from exc
        if event.lastDate != "":
            if event.kind != "recurring":
                raise ValueError("Only recurring events can have a last date.")
            try:
                last = date.fromisoformat(event.lastDate)
                if last.isoformat() != event.lastDate:
                    raise ValueError
            except (TypeError, ValueError) as exc:
                raise ValueError("Use YYYY-MM-DD for the last date.") from exc
            if last < day:
                raise ValueError("The last date cannot be before the first date.")
        if event.visibility not in ("public", "private"):
            raise ValueError("Choose public or private visibility.")
        if event.participationMode not in (DIRECT_JOIN, APPLICATION_REQUIRED):
            raise ValueError("Choose Direct Join or Application Required.")
        if event.participationMode == APPLICATION_REQUIRED and event.kind != "once":
            raise ValueError("Applications for recurring events are not available yet.")
        if event.participationMode == DIRECT_JOIN and event.applicationQuestions:
            raise ValueError("Application questions require Application Required.")
        integer(event.maxPlayers, "Maximum players", 1, 500)
        integer(event.durationMinutes, "Duration", 1, 1440)
        integer(event.voiceLeadMinutes, "Voice lead time", 0, 120)
        for name in ("autoEnroll", "voiceEnabled", "chatEnabled"):
            if type(getattr(event, name)) is not bool:
                raise ValueError(f"{name} must be boolean.")
        if event.remindersEnabled is not None and type(event.remindersEnabled) is not bool:
            raise ValueError("Reminders must be on or off.")
        if event.voiceOpenLeadMinutes is not None:
            integer(event.voiceOpenLeadMinutes, "Voice channel opening lead time", 0, 120)
        return event

    def to_dict(self):
        result = asdict(self)
        result["weekdays"] = list(self.weekdays)
        # Preserve old fingerprints, exact default payloads and V1 import shape.
        if self.participationMode == DIRECT_JOIN:
            result.pop("participationMode")
            result.pop("applicationQuestions")
        else:
            result["applicationQuestions"] = list(self.applicationQuestions)
        if self.remindersEnabled is None:
            result.pop("remindersEnabled")
        if self.voiceOpenLeadMinutes is None:
            result.pop("voiceOpenLeadMinutes")
        if not self.lastDate:
            result.pop("lastDate")
        return result

    def first_instant(self):
        return int(local_instant(date.fromisoformat(self.startDate), time.fromisoformat(self.localTime), self.timezone).timestamp())

    def last_instant(self):
        """Start of the final session; None for a series without a last date."""
        if self.kind == "once":
            return self.first_instant()
        if not self.lastDate:
            return None
        day = date.fromisoformat(self.lastDate)
        origin = date.fromisoformat(self.startDate)
        wall = time.fromisoformat(self.localTime)
        while day > origin:
            if day.weekday() in self.weekdays:
                resolved = local_instant(day, wall, self.timezone)
                if resolved.date() == day:
                    return int(resolved.timestamp())
            day -= timedelta(days=1)
        return self.first_instant()

    def occurrences(self, *, after: int, through: int, limit: int = 100, independent_first=True):
        """Bounded rolling window; never scans from a years-old series origin."""
        integer(limit, "Occurrence limit", 1, 1000)
        if through <= after:
            return []
        tz = ZoneInfo(self.timezone)
        origin = date.fromisoformat(self.startDate)
        wall = time.fromisoformat(self.localTime)
        day = max(origin, datetime.fromtimestamp(after, tz).date() - timedelta(days=1))
        end = datetime.fromtimestamp(through, tz).date()
        if self.lastDate:
            end = min(end, date.fromisoformat(self.lastDate))
        if (end - day).days > 366:
            raise ValueError("Materialization horizon cannot exceed 366 days.")
        result = set()
        first = self.first_instant()
        if self.kind == "once":
            return [first] if after < first <= through else []
        if independent_first and after < first <= through:
            result.add(first)
        while day <= end and len(result) < limit:
            if day.weekday() in self.weekdays:
                resolved = local_instant(day, wall, self.timezone)
                stamp = int(resolved.timestamp())
                if resolved.date() == day and after < stamp <= through:
                    result.add(stamp)
            day += timedelta(days=1)
        return sorted(result)

    def preview(self, now: int, *, independent_first=True):
        if self.kind == "once":
            summary = f"{self.startDate} at {self.localTime} ({self.timezone})"
        else:
            names = [DAY_NAMES[d] for d in self.weekdays]
            days = names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]
            until = f" until {self.lastDate}" if self.lastDate else ""
            summary = f"Every {days} at {self.localTime} ({self.timezone}){until}."
        # Future start dates need a window around the start, not around now.
        origin = self.first_instant()
        start = max(now, origin - 1)
        times = self.occurrences(after=start, through=start + 22 * 86400, limit=3, independent_first=independent_first)
        first = origin if self.kind == "once" or independent_first else None
        return {"summary": summary, "firstOccurrence": first, "nextOccurrence": times[0] if times else None,
                "upcomingOccurrences": times}
