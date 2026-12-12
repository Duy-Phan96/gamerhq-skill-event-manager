"""On-demand occurrence voice via the existing public managed resource port."""
from collections.abc import Mapping
from skill_runtime import ManagementConflictError

from .direct_invites import canonical_member

INITIAL_JOIN_GRACE_SECONDS = 120


def initial_grace(now):
    return now + INITIAL_JOIN_GRACE_SECONDS


def voice_members(event, row):
    allowed = set(row["participants"])
    owner = event.get("ownerId")
    if owner and owner in event["members"]:
        allowed.add(owner)
    allowed.difference_update(event.get("revokedAccess", ()))
    return tuple(sorted(int(value) for value in allowed if canonical_member(value)))


def valid_voice(voice, key):
    return (isinstance(voice, dict) and voice.get("resourceKey") == key
            and canonical_member(voice.get("channelId")))


def join_candidate(event, row, actor, start_at, event_revision, occurrence_revision):
    if (event["status"] != "active" or not event["config"]["voiceEnabled"] or row is None
            or row["startAt"] != start_at or actor not in voice_members(event, row)):
        raise PermissionError("This event voice session is unavailable to you.")
    if event["revision"] != event_revision or row["revision"] != occurrence_revision:
        raise ManagementConflictError("Event session changed. Reopen event controls.")
    return row


async def handle_voice_join(ctx, service, payload):
    actor, guild = getattr(ctx, "actor_id", None), getattr(ctx, "guild_id", None)
    if type(actor) is not int or not 0 < actor < 2**64 or type(guild) is not int or not 0 < guild < 2**64:
        raise PermissionError("A signed-in event participant is required.")
    if (not isinstance(payload, Mapping) or set(payload) != {"eventId", "startAt", "eventRevision", "occurrenceRevision"}
            or any(type(payload[k]) is not int or not 0 < payload[k] < 2**63
                   for k in ("startAt", "eventRevision", "occurrenceRevision"))):
        raise ValueError("Reopen the event voice controls.")
    resources = getattr(ctx, "resources", None)
    if resources is None:
        raise ValueError("Host managed voice resources are unavailable.")
    return await service.join_voice(payload["eventId"], resources, actor=actor,
                                    start_at=payload["startAt"], event_revision=payload["eventRevision"],
                                    occurrence_revision=payload["occurrenceRevision"])
