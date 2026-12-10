"""Official event authorization through an optional public Host actor port."""
ORGANIZE = "event-manager.official.organize.v1"
ADMINISTER = "event-manager.official.administer.v1"


async def allows(ctx, policy, *, subject_id=None):
    actor = getattr(ctx, "actor_id", None)
    authority = getattr(ctx, "management_authority", None)
    if type(actor) is not int or actor <= 0 or authority is None:
        return False
    return (await authority.allows(policy, subject_id=subject_id)) is True


async def require(ctx, policy, *, subject_id=None):
    if not await allows(ctx, policy, subject_id=subject_id):
        raise PermissionError("Current official event authorization is required.")


async def manager(ctx, event):
    if await allows(ctx, ADMINISTER):
        return True
    return (str(getattr(ctx, "actor_id", None)) == event.get("ownerId")
            and await allows(ctx, ORGANIZE))


async def require_manager(ctx, event):
    if event.get("official") is True and not await manager(ctx, event):
        raise PermissionError("Only a current authorized organizer or administrator can manage this official event.")


async def visible(ctx, service, event):
    # Actorless list/get are trusted Host projection reads, not member APIs.
    if event.get("official") is not True or getattr(ctx, "actor_id", None) is None:
        return True
    if event["config"]["visibility"] == "public":
        return True
    actor = str(ctx.actor_id)
    if actor in event["members"] or actor in service.pending_invitee_ids(event):
        return True
    if actor not in event.get("revokedAccess", ()) and any(
            row["status"] in ("scheduled", "active") and actor in row["participants"]
            for row in await service.occurrences(event["id"])):
        return True
    return await manager(ctx, event)


async def require_visible(ctx, service, event):
    if not await visible(ctx, service, event):
        raise PermissionError("This event is unavailable.")


async def editor_payload(ctx, service, op, payload):
    """Classify new creation only; legacy edits cannot alter classification."""
    payload = dict(payload)
    specified = "official" in payload
    classification = payload.pop("official", False)
    if type(classification) is not bool:
        raise ValueError("Official classification must be boolean.")
    event_id = payload.get("eventId") if op != "create" else None
    if event_id:
        event = await service.get(event_id)
        official = event.get("official") is True
        if specified and classification != official:
            raise ValueError("Existing event classification cannot be changed.")
        await require_manager(ctx, event)
        return payload, official, event
    if classification:
        await require(ctx, ORGANIZE)
    return payload, classification, None


async def assignment(ctx, service, payload):
    await require(ctx, ADMINISTER)
    event = await service.get(payload["eventId"])
    organizer = payload.get("organizerId")
    if (event.get("official") is not True or event["status"] == "deleted"
            or not isinstance(organizer, str) or not organizer.isascii()
            or not organizer.isdecimal() or len(organizer) > 20
            or not 0 < int(organizer) < 2**64 or str(int(organizer)) != organizer
            or organizer not in event["members"] or organizer in event.get("revokedAccess", ())):
        raise ValueError("Select an eligible existing member of this official event.")
    if type(payload.get("revision")) is not int or event["revision"] != payload["revision"]:
        from skill_runtime import ManagementConflictError
        raise ManagementConflictError("Event changed. Review organizer assignment again.")
    await require(ctx, ORGANIZE, subject_id=int(organizer))
    await require(ctx, ADMINISTER)
    return event, organizer


async def presentation(ctx, event):
    """Actor-scoped UI hints; not persisted and never accepted as authority."""
    if event.get("official") is not True or getattr(ctx, "actor_id", None) is None:
        return event
    administrator = await allows(ctx, ADMINISTER)
    manages = administrator or (str(ctx.actor_id) == event.get("ownerId") and await allows(ctx, ORGANIZE))
    return {**event, "canManageOfficial": bool(manages), "canReassignOfficial": bool(administrator)}
