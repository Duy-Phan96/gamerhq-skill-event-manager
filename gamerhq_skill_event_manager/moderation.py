"""Bounded public lobby moderation through trusted invocation authority."""
from collections.abc import Mapping
from skill_runtime import ManagementConflictError

from . import official_authority as authority

MODERATE = "event-manager.lobby.moderate.v1"
MODERATION_OPERATIONS = ("lobby-list", "lobby-close-preview", "lobby-close-confirm")
REQUEST_FIELDS = frozenset(("eventId", "startAt", "eventRevision", "occurrenceRevision", "reason"))


def eligible(event, row, now):
    return (event["status"] == "active" and event["config"]["visibility"] == "public"
            and event.get("official") is not True and row is not None
            and row["status"] in ("scheduled", "active")
            and row["startAt"] + row.get("configSnapshot", event["config"])["durationMinutes"] * 60 > now)


def project(event, row):
    # Explicit allowlist; never return raw Event/occurrence state, IDs of
    # participants, private answers, invite tokens, resources or audit reasons.
    return {"eventId": event["id"], "name": event["config"]["name"],
            "startAt": row["startAt"], "status": row["status"],
            "registered": len(set(row["participants"])),
            "capacity": event["config"]["maxPlayers"],
            "eventRevision": event["revision"], "occurrenceRevision": row["revision"]}


class ModerationService:
    def __init__(self, service):
        self.service = service

    async def require(self, ctx):
        guild = getattr(ctx, "guild_id", None)
        actor = getattr(ctx, "actor_id", None)
        if (type(guild) is not int or not 0 < guild < 2**64
                or type(actor) is not int or not 0 < actor < 2**64
                or not await authority.allows(ctx, MODERATE)):
            raise PermissionError("Current lobby moderation authorization is required.")
        return actor

    async def preview(self, ctx, payload):
        actor = await self.require(ctx)
        if not isinstance(payload, Mapping) or set(payload) != REQUEST_FIELDS:
            raise ValueError("Choose a lobby and review its closure.")
        start = payload["startAt"]
        reason = payload["reason"]
        if (type(start) is not int or not 0 < start < 2**63
                or type(payload["eventRevision"]) is not int or type(payload["occurrenceRevision"]) is not int
                or not isinstance(reason, str) or not 1 <= len(reason.strip()) <= 300):
            raise ValueError("Choose a current session and enter a reason (1–300 characters).")
        try:
            event = await self.service.get(payload["eventId"])
        except ValueError:
            raise ValueError("Lobby is unavailable for moderation.") from None
        if event["status"] != "active" or event["config"]["visibility"] != "public" or event.get("official") is True:
            raise ValueError("Lobby is unavailable for moderation.")
        row = next((r for r in await self.service.occurrences(event["id"]) if r["startAt"] == start), None)
        if not eligible(event, row, self.service.clock()):
            raise ValueError("Lobby is unavailable for moderation.")
        if (event["revision"] != payload["eventRevision"] or row["revision"] != payload["occurrenceRevision"]):
            raise ManagementConflictError("Lobby changed. Open a new closure review.")
        if await self.require(ctx) != actor:
            raise PermissionError("Current lobby moderation authorization is required.")
        return {**project(event, row), "actorId": str(actor), "reason": reason.strip(),
                "retention": "Only this session will be cancelled. Event, chat, other sessions and history are retained."}

    async def handle(self, ctx, op, payload):
        if op == "lobby-list":
            actor = await self.require(ctx)
            if payload != {}:
                raise ValueError("Unexpected lobby list input.")
            rows = []
            for event in await self.service.list():
                if event["status"] != "active" or event["config"]["visibility"] != "public" or event.get("official") is True:
                    continue
                row = self.service.current_session(event, await self.service.occurrences(event["id"]), self.service.clock())
                if eligible(event, row, self.service.clock()):
                    rows.append(project(event, row))
            if await self.require(ctx) != actor:
                raise PermissionError("Current lobby moderation authorization is required.")
            return {"lobbies": sorted(rows, key=lambda row: (row["startAt"], row["eventId"]))}
        if op == "lobby-close-preview":
            return await self.preview(ctx, payload)
        if op != "lobby-close-confirm":
            raise ValueError("Unknown moderation operation.")
        actor = await self.require(ctx)
        if (not isinstance(payload, Mapping) or set(payload) != {"preview", "confirmed"}
                or payload["confirmed"] is not True or not isinstance(payload["preview"], Mapping)):
            raise ValueError("Confirm the reviewed lobby closure.")
        proof = payload["preview"]
        if proof.get("actorId") != str(actor) or not REQUEST_FIELDS <= proof.keys():
            raise PermissionError("This closure review belongs to another actor.")
        request = {key: proof[key] for key in REQUEST_FIELDS}
        if await self.preview(ctx, request) != proof:
            raise ManagementConflictError("Lobby changed. Open a new closure review.")
        # transition rechecks exact event and occurrence revisions, public
        # nonofficial scope, status, time and existing effect claim atomically.
        if await self.require(ctx) != actor:
            raise PermissionError("Current lobby moderation authorization is required.")
        await self.service.transition(request["eventId"], request["startAt"], "cancelled",
            revision=request["occurrenceRevision"], event_revision=request["eventRevision"],
            moderation_audit={"actorId": str(actor), "reason": proof["reason"]})
        return {"eventId": request["eventId"], "startAt": request["startAt"], "state": "cancelled",
                "synchronizationPending": True}
