"""Native occurrence presence ledger for Say Thanks (GamerHQ #511 R3).

Event voice is event-scoped (``event-voice.v1:<event>``). Presence is counted
per scheduled occurrence: only while that occurrence is active, inside its
scheduled bounds and inside the current managed event voice channel. The
trusted Host proves each segment from two gateway observations (at most 60
seconds apart). No inference from registration, wall time or downtime.
"""
import json

from skill_runtime import ManagementConflictError

from .completion import _native
from .direct_invites import canonical_member
from .event_voice import eligible_members, resource_key, state_key
from .voice_lifecycle import valid_voice

PREFIX = "presence.v1:"
MAX_SEGMENT_SECONDS = 60
MAX_RECORD_BYTES = 60_000
QUALIFIED_SECONDS = 3600
MAX_AUTHORITIES = 200


def _positive(value):
    return type(value) is int and 0 < value < 2**63


def _union(intervals, addition):
    merged = []
    for left, right in sorted([*intervals, addition]):
        if merged and left <= merged[-1][1]:
            merged[-1][1] = max(right, merged[-1][1])
        else:
            merged.append([left, right])
    return merged


def _seconds(intervals):
    return sum(right - left for left, right in intervals)


def presence_key(occurrence_id, member):
    return PREFIX + occurrence_id + ":" + member


def totals(record):
    if record is None:
        return {"seconds": 0, "hostedSeconds": 0}
    return {"seconds": _seconds(record["intervals"]),
            "hostedSeconds": _seconds(record["hostIntervals"])}


def ends_at(event, row):
    duration = row.get("configSnapshot", event["config"])["durationMinutes"]
    if type(duration) is not int or not 1 <= duration <= 1440:
        raise ValueError("Invalid occurrence duration.")
    return row["startAt"] + duration * 60


def active_row(event, rows, now, *, epoch, place=False):
    """The one active native occurrence inside its scheduled bounds.

    A Host fixed meeting place (an existing voice channel such as a lounge)
    replaces the managed event voice, so it does not need ``voiceEnabled``.
    """
    if (event.get("status") != "active" or not (place or event["config"].get("voiceEnabled"))
            or not _native(event, {})):
        return None
    for row in rows:
        if (row.get("status") == "active" and _native(event, row)
                and epoch <= row["startAt"] <= now < ends_at(event, row)):
            return row
    return None


def valid_places(places):
    """Host fixed meeting places: {eventId: voice channel id} (bounded)."""
    if places is None:
        return {}
    if (not isinstance(places, dict) or len(places) > MAX_AUTHORITIES
            or not all(isinstance(k, str) and 0 < len(k) <= 128 and canonical_member(v)
                       for k, v in places.items())):
        raise ValueError("Invalid fixed meeting places.")
    return dict(places)


def current_voice(state, event_id):
    if not isinstance(state, dict) or state.get("pending"):
        return None
    voice = state.get("voice")
    return voice if valid_voice(voice, resource_key(event_id)) else None


class PresenceLedger:
    def __init__(self, service):
        self.service = service
        self.storage = service.storage

    async def _authority(self, event_id, *, epoch, place=None):
        event = await self.service.get(event_id)
        rows = await self.service.occurrences(event_id)
        row = active_row(event, rows, self.service.clock(), epoch=epoch, place=place is not None)
        voice_key = state_key(event_id)
        voice_state = await self.storage.get(voice_key)
        voice = {"channelId": place} if place is not None else current_voice(voice_state, event_id)
        if row is None or voice is None:
            return None
        return event, rows, row, voice_key, voice_state, voice

    async def authorities(self, *, epoch, places=None):
        """Trusted Host projection of occurrences that can collect presence.

        ``places`` maps event ids to a Host fixed meeting place (voice channel
        id). Such an event counts presence in that channel instead of a
        managed event voice.
        """
        if not _positive(epoch):
            raise ValueError("Invalid Say Thanks epoch.")
        places = valid_places(places)
        result = []
        async for key in self.service.keys("event.v2:"):
            event = await self.storage.get(key)
            place = places.get(event["id"]) if event else None
            if (not event or event.get("status") != "active"
                    or not (place or event["config"].get("voiceEnabled"))):
                continue
            found = await self._authority(event["id"], epoch=epoch, place=place)
            if found is None:
                continue
            event, rows, row, _key, _state, voice = found
            result.append({"eventId": event["id"], "startAt": row["startAt"],
                           "endAt": ends_at(event, row), "channelId": voice["channelId"],
                           "eventRevision": event["revision"], "revision": row["revision"],
                           "members": [str(member) for member in eligible_members(self.service, event, rows)],
                           "fixedPlace": place is not None})
            if len(result) >= MAX_AUTHORITIES:
                break
        return {"occurrences": result}

    async def record(self, *, event_id, start_at, member, channel_id,
                     event_revision, occurrence_revision, observed_from,
                     observed_until, epoch, fixed_place=False):
        """Add one Host-confirmed segment (<= 60 s) to the occurrence ledger."""
        if (not canonical_member(member) or not canonical_member(channel_id)
                or not all(_positive(v) for v in (start_at, event_revision,
                    occurrence_revision, observed_from, observed_until, epoch))
                or not epoch <= start_at <= observed_from < observed_until
                or observed_until - observed_from > MAX_SEGMENT_SECONDS
                or observed_until > self.service.clock()):
            raise ValueError("Invalid confirmed presence interval.")
        event_key = self.service.key(event_id)
        found = await self._authority(event_id, epoch=epoch, place=channel_id if fixed_place else None)
        if found is None:
            raise PermissionError("Native occurrence presence is unavailable.")
        event, rows, row, voice_key, voice_state, voice = found
        identity = f"{event_id}:{start_at}"
        if row["id"] != identity or row["startAt"] != start_at:
            raise ManagementConflictError("Occurrence changed. Use the current occurrence.")
        if (event["revision"] != event_revision or row["revision"] != occurrence_revision
                or voice["channelId"] != channel_id):
            raise ManagementConflictError("Occurrence voice authority changed.")
        if int(member) not in eligible_members(self.service, event, rows):
            raise PermissionError("Member has no occurrence voice access.")
        if observed_until > ends_at(event, row):
            raise ValueError("Observation exceeds scheduled occurrence.")
        key = presence_key(identity, member)
        before = await self.storage.get(key)
        if before is not None and before.get("epoch") != epoch:
            raise ManagementConflictError("Presence policy epoch changed.")
        current = before or {"epoch": epoch, "intervals": [], "hostIntervals": []}
        interval = [observed_from, observed_until]
        after = {**current, "intervals": _union(current["intervals"], interval)}
        if event.get("ownerId") == member:
            after["hostIntervals"] = _union(current["hostIntervals"], interval)
        if len(json.dumps(after, separators=(",", ":")).encode()) > MAX_RECORD_BYTES:
            raise ValueError("Presence record exceeds bounded storage; review required.")
        row_key = "occurrence.v2:" + identity
        if not await self.storage.transact(
            checks={event_key: event, row_key: row, voice_key: voice_state, key: before,
                    "effect.v1:" + event_id: None},
            writes={key: after},
        ):
            raise ManagementConflictError("Presence changed. Retry verified observation.")
        return totals(after)

    async def read(self, *, occurrence, member, epoch):
        if not canonical_member(member) or not _positive(epoch):
            raise ValueError("Invalid presence identity.")
        record = await self.storage.get(presence_key(occurrence, member))
        if record is not None and record.get("epoch") != epoch:
            return totals(None)
        return totals(record)

    async def members(self, occurrence, *, epoch, limit=500):
        """Members with any confirmed presence in one occurrence (bounded)."""
        prefix = PREFIX + occurrence + ":"
        result, after = {}, ""
        while len(result) < limit:
            page = await self.storage.list_keys(prefix=prefix, after=after, limit=100)
            for key in page:
                member = key.removeprefix(prefix)
                record = await self.storage.get(key)
                if canonical_member(member) and record and record.get("epoch") == epoch:
                    seconds = totals(record)["seconds"]
                    if seconds > 0:
                        result[member] = seconds
            if len(page) < 100:
                break
            after = page[-1]
        return result
