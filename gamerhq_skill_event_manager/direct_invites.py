"""Newly issued named invitations grant chat access, never membership or RSVP."""
from collections.abc import Mapping
import uuid

from skill_runtime import ManagementConflictError
from . import official_authority as authority

INVITE_OPERATIONS = ("invite-notification-claim", "invite-notification-result")
CLAIM_SECONDS = 120


def canonical_member(value):
    return (isinstance(value, str) and value.isascii() and value.isdecimal()
            and len(value) <= 20 and 0 < int(value) < 2**64 and str(int(value)) == value)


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
        added = {user for user in added if canonical_member(user)}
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
            if user in pending and canonical_member(user) and type(expiries.get(user)) is int and now < expiries[user]
            and type(gen) is int and gen > 0}


class DirectInviteService:
    def __init__(self, service):
        self.events = service
        self.storage = service.storage

    async def manager(self, ctx, event):
        guild = getattr(ctx, "guild_id", None)
        if type(guild) is not int or not 0 < guild < 2**64 or not await can_issue(ctx, event):
            raise PermissionError("Only a current authorized event manager may notify invitees.")
        return str(ctx.actor_id)

    async def handle(self, ctx, op, payload):
        expected = {"eventId", "memberId", "generation"}
        if op == "invite-notification-result":
            expected |= {"attemptId", "delivered"}
        if not isinstance(payload, Mapping) or set(payload) != expected:
            raise ValueError("Invalid invitation notification request.")
        member, gen = payload["memberId"], payload["generation"]
        if not canonical_member(member) or type(gen) is not int or gen < 1:
            raise ValueError("Invalid invitation generation.")
        event = await self.events.get(payload["eventId"])
        actor = await self.manager(ctx, event)
        key = f"invite-notification.v1:{event['id']}:{member}:{gen}"
        record = await self.storage.get(key)
        event_key = self.events.key(event["id"])
        if op == "invite-notification-result":
            if (not record or record["actorId"] != actor or record["attemptId"] != payload["attemptId"]
                    or type(payload["delivered"]) is not bool):
                raise ManagementConflictError("Notification attempt changed.")
            status = "delivered" if payload["delivered"] else "unconfirmed"
            if record["state"] == status:
                return {"notificationState": status}
            if record["state"] != "claimed":
                raise ManagementConflictError("Notification result already recorded.")
            after = {**record, "state": status, "recordedAt": self.events.clock()}
            if not await self.storage.transact(checks={event_key: event, key: record}, writes={key: after}):
                raise ManagementConflictError("Invitation notification changed.")
            return {"notificationState": status}
        if op != "invite-notification-claim":
            raise ValueError("Unknown notification operation.")
        now = self.events.clock()
        chat = event.get("chat") or {}
        if (chat_grants(event, now).get(member) != gen or event.get("directInviteSynced", {}).get(member) != gen
                or chat.get("resourceKey") != event["resourceKey"]
                or not canonical_member(chat.get("channelId"))):
            return {"notificationState": "unavailable", "sendAuthorized": False}
        if record:
            state = record["state"]
            if state == "claimed" and record["expiresAt"] <= now:
                state = "unconfirmed"
            return {"notificationState": state, "sendAuthorized": False}
        if await self.manager(ctx, event) != actor:
            raise PermissionError("Invitation manager changed.")
        rows = await self.events.occurrences(event["id"])
        now = self.events.clock()
        current = self.events.current_session(event, rows, now)
        if not current or chat_grants(event, now).get(member) != gen:
            return {"notificationState": "unavailable", "sendAuthorized": False}
        expires = min(now + CLAIM_SECONDS, event["invitationExpiresAt"][member])
        claim = {"actorId": actor, "attemptId": uuid.uuid4().hex, "state": "claimed", "expiresAt": expires}
        checks = {event_key: event, "effect.v1:" + event["id"]: None, key: None,
                  "occurrence.v2:" + current["id"]: current}
        if not await self.storage.transact(checks=checks, writes={key: claim}):
            raise ManagementConflictError("Invitation changed; synchronize before sending.")
        return {"notificationState": "claimed", "sendAuthorized": True, "eventId": event["id"],
                "memberId": member, "generation": gen, "attemptId": claim["attemptId"], "expiresAt": expires,
                "resourceKey": event["resourceKey"], "channelId": chat["channelId"], "name": event["config"]["name"]}
