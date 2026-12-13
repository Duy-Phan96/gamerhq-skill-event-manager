"""Event-scoped temporary voice. Schedule/attendance records are read-only here."""
from collections.abc import Mapping
import uuid

from skill_runtime import ManagementConflictError

from .direct_invites import canonical_member
from .voice_lifecycle import initial_grace, valid_voice


def state_key(event_id):
    return "event-voice.v1:" + event_id


def resource_key(event_id):
    return "voice:" + event_id


def eligible_members(service, event, rows):
    # Permanent members may use voice independently of the calendar. Until
    # membership V2, retain eligibility of accepted current session players.
    members = set(event["members"])
    current = service.current_session(event, rows, service.clock())
    if current:
        members.update(current["participants"])
    members.difference_update(set(event.get("invited", ())) - set(event["members"]))
    members.difference_update(event.get("revokedAccess", ()))
    return tuple(sorted(int(value) for value in members if canonical_member(value)))


async def join(ctx, service, payload):
    actor, guild = getattr(ctx, "actor_id", None), getattr(ctx, "guild_id", None)
    if type(actor) is not int or not 0 < actor < 2**64 or type(guild) is not int or not 0 < guild < 2**64:
        raise PermissionError("Use this event as a current server member.")
    if (not isinstance(payload, Mapping) or set(payload) != {"eventId", "eventRevision"}
            or type(payload["eventRevision"]) is not int or payload["eventRevision"] <= 0):
        raise ValueError("Reopen the event voice controls.")
    resources = getattr(ctx, "resources", None)
    if resources is None:
        raise ValueError("Event voice resources are unavailable.")
    event_id = payload["eventId"]
    event = await service.get(event_id)
    if event["revision"] != payload["eventRevision"]:
        raise ManagementConflictError("Event changed. Reopen event controls.")
    if event["status"] != "active" or not event["config"]["voiceEnabled"]:
        raise PermissionError("Event voice is disabled or this event is inactive.")
    lock = "effect.v1:" + event_id
    event_key = service.key(event_id)
    key = state_key(event_id)
    token = {"token": str(uuid.uuid4()), "startedAt": service.clock()}
    if not await service.storage.transact(checks={event_key: event, lock: None}, writes={lock: token}):
        raise ManagementConflictError("Event synchronization is in progress; retry.")
    try:
        rows = await service.occurrences(event_id)
        members = eligible_members(service, event, rows)
        if actor not in members:
            raise PermissionError("Only accepted event members or current participants may join voice.")
        if any(row.get("voice") for row in rows):
            raise ManagementConflictError("Previous event voice is still being retired; try after it is empty.")
        before = await service.storage.get(key)
        if before and before.get("pending"):
            raise ManagementConflictError("Previous voice creation requires reconciliation.")
        intent = {"voice": before.get("voice") if before else None, "pending": True}
        # Record intent before the external call. A lost response must not
        # lead to a second independent voice room.
        if not await service.storage.transact(checks={event_key: event, lock: token, key: before},
                                              writes={key: intent}):
            raise ManagementConflictError("Event voice changed; retry.")
        room = await resources.ensure_voice(key=resource_key(event_id),
                                            name=event["config"]["name"], member_ids=members)
        if not valid_voice(room, resource_key(event_id)):
            raise ValueError("Host could not verify the event voice resource.")
        after = {"voice": dict(room), "pending": False, "joinGraceUntil": initial_grace(service.clock())}
        if not await service.storage.transact(checks={event_key: event, lock: token, key: intent},
                                              writes={key: after}):
            raise ManagementConflictError("Event voice changed during synchronization.")
        return {"eventId": event_id, "resourceKey": room["resourceKey"],
                "channelId": room["channelId"], "joinGraceUntil": after["joinGraceUntil"]}
    finally:
        await service.storage.transact(checks={lock: token}, writes={lock: None})


async def reconcile(service, event, rows, resources, lock, token):
    """Called under the existing per-event effect claim. Never creates voice."""
    key = state_key(event["id"])
    before = await service.storage.get(key)
    if not before or (not before.get("voice") and not before.get("pending")):
        return
    room_key = resource_key(event["id"])
    active = event["status"] == "active" and event["config"]["voiceEnabled"]
    if (before.get("pending") or not active
            or service.clock() >= before.get("joinGraceUntil", 0)):
        if await resources.retire_voice(key=room_key):
            after = {"voice": None, "pending": False}
            if not await service.storage.transact(checks={lock: token, key: before}, writes={key: after}):
                raise ManagementConflictError("Event voice changed during cleanup.")
            return
    # The scheduler's Host port cannot create a missing room. It can recover a
    # known managed identity after a lost response, or fail closed if unknown.
    # Reconcile current ACLs even on a previously occupied pending room.
    members = eligible_members(service, event, rows) if active else ()
    room = await resources.ensure_voice(key=room_key, name=event["config"]["name"], member_ids=members)
    if (not valid_voice(room, room_key) or
            (before.get("voice") and room["channelId"] != before["voice"]["channelId"])):
        raise ValueError("Existing event voice identity changed; Host review required.")
    if before.get("pending"):
        after = {"voice": dict(room), "pending": False, "joinGraceUntil": initial_grace(service.clock())}
        if not await service.storage.transact(checks={lock: token, key: before}, writes={key: after}):
            raise ManagementConflictError("Event voice changed during recovery.")

async def retire_departed(ctx, service, payload):
    """Trusted Host continuation; the managed-resource port owns occupancy proof."""
    guild = getattr(ctx, "guild_id", None)
    if getattr(ctx, "actor_id", None) is not None or type(guild) is not int or not 0 < guild < 2**64:
        raise PermissionError("Event voice retirement requires trusted Host departure evidence.")
    if (not isinstance(payload, Mapping) or set(payload) != {"eventId", "channelId"}
            or not canonical_member(payload["channelId"])):
        raise ValueError("Invalid event voice retirement identity.")
    resources = getattr(ctx, "resources", None)
    if resources is None:
        raise ValueError("Host managed voice resources are unavailable.")
    event_id = payload["eventId"]
    event = await service.get(event_id)
    event_key, key = service.key(event_id), state_key(event_id)
    lock = "effect.v1:" + event_id
    before = await service.storage.get(key)
    room_key = resource_key(event_id)
    if (not before or before.get("pending") or not valid_voice(before.get("voice"), room_key)
            or before["voice"]["channelId"] != payload["channelId"]):
        return {"retired": False}
    token = {"token": str(uuid.uuid4()), "startedAt": service.clock()}
    if not await service.storage.transact(checks={event_key: event, key: before, lock: None},
                                          writes={lock: token}):
        raise ManagementConflictError("Event synchronization is in progress; retry.")
    try:
        # The Host must recheck the exact owned channel, current gateway
        # emptiness and pending join requests under its resource lease.
        # This operation intentionally does not materialize occurrences or
        # reconcile chat, membership, reminders or attendance.
        if not await resources.retire_voice(key=room_key):
            return {"retired": False}
        if not await service.storage.transact(checks={lock: token, key: before},
                                              writes={key: {"voice": None, "pending": False}}):
            raise ManagementConflictError("Event voice changed during retirement.")
        return {"retired": True}
    finally:
        await service.storage.transact(checks={lock: token}, writes={lock: None})
