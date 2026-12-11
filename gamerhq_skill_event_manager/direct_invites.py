"""Newly issued named invitations grant chat access, never membership or RSVP."""
from . import official_authority as authority


def native(event):
    return not any(key in event for key in ("legacy", "legacyEventIds", "legacyRecurrence"))


async def can_issue(ctx, event):
    actor = getattr(ctx, "actor_id", None)
    if type(actor) is not int or not 0 < actor < 2**64 or not event or not native(event):
        return False
    if event.get("official") is True:
        return await authority.manager(ctx, event)
    return str(actor) == event.get("ownerId") or await authority.allows(ctx, authority.ADMINISTER)


def prune_grants(event):
    if "directInviteGenerations" not in event:
        return
    pending = set(event["invited"]) - set(event["members"]) - set(event.get("revokedAccess", ()))
    if event["status"] == "deleted":
        pending.clear()
    generations = {user: gen for user, gen in event["directInviteGenerations"].items() if user in pending}
    event["directInviteGenerations"] = generations
    if "directInviteSynced" in event:
        event["directInviteSynced"] = {user: gen for user, gen in event["directInviteSynced"].items()
                                       if generations.get(user) == gen}


def revise_grants(before, after, *, issue):
    if issue is True and native(after):
        added = set(after["invited"]) - set(before.get("invited", ())) - set(after.get("revokedAccess", ()))
        if added:
            after["directInviteGenerations"] = {**before.get("directInviteGenerations", {}),
                                               **dict.fromkeys(added, after["revision"])}
    prune_grants(after)


def chat_grants(event, now):
    if event["status"] != "active" or not event["config"]["chatEnabled"] or not native(event):
        return {}
    pending = set(event["invited"]) - set(event["members"]) - set(event.get("revokedAccess", ()))
    expiries = event.get("invitationExpiresAt", {})
    return {user: gen for user, gen in event.get("directInviteGenerations", {}).items()
            if user in pending and type(expiries.get(user)) is int and now < expiries[user]
            and type(gen) is int and gen > 0}
