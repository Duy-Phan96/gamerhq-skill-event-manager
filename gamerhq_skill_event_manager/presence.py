"""Internal native occurrence presence ledger; deliberately not an exposed API.

A future trusted Host adapter must prove a continuous human voice observation
and unchanged event/occurrence/generation authority across both endpoints.
No inference from registration, elapsed wall time, cached state or downtime.
"""
import json

from skill_runtime import ManagementConflictError

from .completion import _native
from .direct_invites import canonical_member
from .voice_lifecycle import valid_voice, voice_members

PREFIX = "presence.v1:"
MAX_SEGMENT_SECONDS = 60
MAX_RECORD_BYTES = 60_000
QUALIFIED_SECONDS = 3600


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


class PresenceLedger:
    def __init__(self, service):
        self.service = service
        self.storage = service.storage

    async def record(self, *, event_id, start_at, member, channel_id,
                     event_revision, occurrence_revision, observed_from,
                     observed_until, epoch):
        """Internal-only confirmed observation; epoch supplied by trusted policy.

        One current channel ID is the voice generation. A different generation
        may contribute future verified segments to the same occurrence.
        """
        if (not canonical_member(member) or not canonical_member(channel_id)
                or not all(_positive(v) for v in (start_at, event_revision,
                    occurrence_revision, observed_from, observed_until, epoch))
                or not epoch <= start_at <= observed_from < observed_until
                or observed_until - observed_from > MAX_SEGMENT_SECONDS
                or observed_until > self.service.clock()):
            raise ValueError("Invalid confirmed presence interval.")
        event_key = self.service.key(event_id)
        event = await self.service.get(event_id)
        identity = f"{event_id}:{start_at}"
        row_key = "occurrence.v2:" + identity
        row = await self.storage.get(row_key)
        if (not row or row.get("id") != identity or row.get("startAt") != start_at
                or not _native(event, row) or event["status"] != "active"
                or row["status"] != "active"
                or not event["config"]["voiceEnabled"]):
            raise PermissionError("Native occurrence presence is unavailable.")
        voice = row.get("voice")
        if (event["revision"] != event_revision
                or row["revision"] != occurrence_revision
                or not valid_voice(voice, "voice:" + identity)
                or voice["channelId"] != channel_id):
            raise ManagementConflictError("Occurrence voice authority changed.")
        if int(member) not in voice_members(event, row):
            raise PermissionError("Member has no occurrence voice access.")
        duration = row.get("configSnapshot", event["config"])["durationMinutes"]
        if type(duration) is not int or not 1 <= duration <= 1440:
            raise ValueError("Invalid occurrence duration.")
        if observed_until > start_at + duration * 60:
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
        # Full snapshots + effect lock protect against transfers, generation
        # replacement, revocation and concurrent interval commits.
        if not await self.storage.transact(
            checks={event_key: event, row_key: row, key: before,
                    "effect.v1:" + event_id: None},
            writes={key: after},
        ):
            raise ManagementConflictError("Presence changed. Retry verified observation.")
        return totals(after)

    async def read(self, *, event_id, start_at, member, epoch):
        """Internal only; no permissionless member-history projection."""
        self.service.key(event_id)
        if not canonical_member(member) or not _positive(start_at) or not _positive(epoch):
            raise ValueError("Invalid presence identity.")
        record = await self.storage.get(presence_key(f"{event_id}:{start_at}", member))
        if record is not None and record.get("epoch") != epoch:
            raise ManagementConflictError("Presence policy epoch changed.")
        return totals(record)
