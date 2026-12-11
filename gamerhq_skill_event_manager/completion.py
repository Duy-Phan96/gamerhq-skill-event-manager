"""Post-session host attestation and durable, tenant-local completion evidence.

No XP or external delivery in the Event Manager. Existing lifecycle and
registration behavior remains unchanged. The Host may consume only an
explicitly attested, immutable completion receipt.
"""
import re

from skill_runtime import ManagementConflictError
from .domain import member_ids
from . import official_authority as official

COMPLETION_OPERATIONS = ("completion-preview", "completion-confirm", "completion-pending", "completion-ack")
RECEIPT = "completion.v1:"
PENDING = "completion-pending.v1:"
IDENTITY = re.compile(r"[a-zA-Z0-9-]{1,64}:[1-9][0-9]{0,18}")
WINDOW_SECONDS = 72 * 3600


def _identity(value):
    return type(value) is int and 0 < value < 2**64


def _canonical_member(value):
    return isinstance(value, str) and len(value) <= 20 and value.isascii() and value.isdecimal() and (
        _identity(int(value)) and str(int(value)) == value)


def _native(event, row):
    return not any(key in event for key in ("legacy", "legacyEventIds", "legacyRecurrence")) and "legacy" not in row


def lifecycle_evidence(event, before, after, *, now):
    """Capture provenance in the existing atomic occurrence transition.

    Early/manual transitions retain old lifecycle semantics, but cannot create
    progression evidence. A previously active or imported session is not
    retroactively enrolled. Scheduler completion alone is never an award.
    """
    if not _native(event, before):
        return
    owner = event.get("ownerId")
    start = before["startAt"]
    end = start + before.get("configSnapshot", event["config"])["durationMinutes"] * 60
    if after["status"] == "active" and _canonical_member(owner) and start <= now < end:
        after["completionSnapshot"] = {"hostId": owner, "official": event.get("official") is True,
            "activatedAt": now, "scheduledEndAt": end}
    elif after["status"] == "completed":
        snapshot = before.get("completionSnapshot")
        if (isinstance(snapshot, dict) and snapshot["hostId"] == owner
                and snapshot["official"] == (event.get("official") is True)
                and start <= snapshot["activatedAt"] < snapshot["scheduledEndAt"] <= now):
            after["completionSnapshot"] = {**snapshot, "completedAt": now}


class CompletionService:
    def __init__(self, service):
        self.service = service
        self.storage = service.storage

    @staticmethod
    def _guild(ctx):
        guild = getattr(ctx, "guild_id", None)
        if not _identity(guild):
            raise PermissionError("Trusted guild scope is required.")
        return guild

    @staticmethod
    def _trusted_host(ctx):
        if getattr(ctx, "actor_id", None) is not None:
            raise PermissionError("Completion delivery is a trusted Host operation.")

    @staticmethod
    def _receipt_id(value):
        if not isinstance(value, str) or not IDENTITY.fullmatch(value):
            raise ValueError("Invalid completion receipt identity.")
        return value

    async def _candidate(self, ctx, payload):
        guild = self._guild(ctx)
        actor = getattr(ctx, "actor_id", None)
        if not _identity(actor):
            raise PermissionError("Use the existing event management view as its host.")
        event_id, start = payload.get("eventId"), payload.get("startAt")
        if type(start) is not int or not 0 < start < 2**63:
            raise ValueError("Invalid occurrence start.")
        event = await self.service.get(event_id)
        # Do not expose a private roster to non-host callers.
        if event.get("ownerId") != str(actor) or str(actor) not in event["members"]:
            raise PermissionError("Only the current event host may confirm its completion.")
        await official.require_manager(ctx, event)
        ident = self._receipt_id(f"{event_id}:{start}")
        key = "occurrence.v2:" + ident
        row = await self.storage.get(key)
        now = self.service.clock()
        snapshot = (row or {}).get("completionSnapshot", {})
        completed = snapshot.get("completedAt") if isinstance(snapshot, dict) else None
        if (not row or row.get("status") != "completed" or event["status"] == "deleted"
                or not _native(event, row) or type(completed) is not int
                or not start < completed <= now < completed + WINDOW_SECONDS
                or snapshot.get("hostId") != str(actor)
                or snapshot.get("official") != (event.get("official") is True)):
            raise ValueError("No eligible completed occurrence for this host.")
        if (type(payload.get("eventRevision")) is not int or payload["eventRevision"] != event["revision"]
                or type(payload.get("revision")) is not int or payload["revision"] != row["revision"]):
            raise ManagementConflictError("Event or occurrence changed. Reopen completion review.")
        participants = member_ids(row["participants"])
        if any(not _canonical_member(member) for member in participants):
            raise ValueError("Occurrence participant identity is invalid.")
        checks = {self.service.key(event_id): event, key: row, "effect.v1:" + event_id: None}
        return guild, actor, event, row, snapshot, ident, participants, checks

    async def handle(self, ctx, op, payload):
        guild = self._guild(ctx)
        if op == "completion-pending":
            self._trusted_host(ctx)
            return await self.pending(guild, payload)
        if op == "completion-ack":
            self._trusted_host(ctx)
            return await self.ack(guild, payload)
        if op not in ("completion-preview", "completion-confirm"):
            raise ValueError("Unsupported completion operation.")
        permitted = {"eventId", "startAt", "eventRevision", "revision"}
        if op == "completion-confirm":
            permitted |= {"attendance", "hostSuccessful"}
        if set(payload) != permitted:
            raise ValueError("Use only the reviewed completion fields.")
        guild, actor, event, row, snapshot, ident, participants, checks = await self._candidate(ctx, payload)
        receipt_key, pending_key = RECEIPT + ident, PENDING + ident
        previous = await self.storage.get(receipt_key)
        if op == "completion-preview":
            checks[receipt_key] = previous
            if not await self.storage.transact(checks=checks, writes={}):
                raise ManagementConflictError("Completion changed. Reopen the event.")
            return {"eventId": event["id"], "startAt": row["startAt"], "eventRevision": event["revision"],
                "revision": row["revision"], "completedAt": snapshot["completedAt"],
                "participants": participants, "attendance": row.get("attendance", []),
                "alreadyConfirmed": previous is not None}
        attendance = member_ids(payload["attendance"])
        successful = payload["hostSuccessful"]
        if (type(successful) is not bool or not attendance
                or any(not _canonical_member(member) for member in attendance)
                or not set(attendance) <= set(participants)
                or (successful and str(actor) not in attendance)):
            raise ValueError("Confirm actual attendance from this session, including the host for a host reward.")
        evidence = {"receiptId": ident, "guildId": guild, "eventId": event["id"], "startAt": row["startAt"],
            "completedAt": snapshot["completedAt"], "status": "completed",
            "attendance": attendance, "confirmedHostId": str(actor) if successful else None,
            "official": snapshot["official"]}
        if previous is not None:
            if previous.get("evidence") != evidence or previous.get("confirmedBy") != str(actor):
                raise ManagementConflictError("This occurrence already has immutable completion evidence.")
            return {"receiptId": ident, "confirmed": True, "deliveryState": previous["deliveryState"]}
        # Recheck the existing official authority immediately before commit.
        await official.require_manager(ctx, event)
        checks.update({receipt_key: None, pending_key: None})
        record = {"evidence": evidence, "confirmedBy": str(actor), "confirmedAt": self.service.clock(),
            "deliveryState": "pending"}
        if not await self.storage.transact(checks=checks, writes={receipt_key: record, pending_key: {"receiptId": ident}}):
            raise ManagementConflictError("Completion changed. Retry the same reviewed confirmation.")
        return {"receiptId": ident, "confirmed": True, "deliveryState": "pending"}

    async def pending(self, guild, payload):
        if set(payload) - {"after", "limit"}:
            raise ValueError("Invalid completion page.")
        limit, after = payload.get("limit", 10), payload.get("after", "")
        if type(limit) is not int or not 1 <= limit <= 25:
            raise ValueError("Completion page size must be 1–25.")
        if after != "":
            self._receipt_id(after)
        keys = await self.storage.list_keys(prefix=PENDING, after=PENDING + after if after else "", limit=limit + 1)
        evidence = []
        for key in keys[:limit]:
            ident = self._receipt_id(key.removeprefix(PENDING))
            record = await self.storage.get(RECEIPT + ident)
            # Concurrent acknowledgements may remove a pointer after listing.
            if record and record.get("deliveryState") == "acknowledged":
                continue
            if (not record or record.get("deliveryState") != "pending"
                    or record.get("evidence", {}).get("receiptId") != ident
                    or record["evidence"].get("guildId") != guild):
                raise ManagementConflictError("Completion delivery state cannot be verified.")
            evidence.append(record["evidence"])
        return {"receipts": evidence,
            "nextCursor": keys[limit-1].removeprefix(PENDING) if len(keys) > limit else None}

    async def ack(self, guild, payload):
        if set(payload) != {"receiptId"}:
            raise ValueError("A completion receipt identity is required.")
        ident = self._receipt_id(payload["receiptId"])
        key, pending_key = RECEIPT + ident, PENDING + ident
        before = await self.storage.get(key)
        if not before or before.get("evidence", {}).get("guildId") != guild:
            raise ValueError("Completion receipt is unavailable.")
        if before["deliveryState"] == "acknowledged":
            return {"receiptId": ident, "acknowledged": True}
        pointer = await self.storage.get(pending_key)
        if before["deliveryState"] != "pending" or pointer != {"receiptId": ident}:
            raise ManagementConflictError("Completion delivery state cannot be verified.")
        after = {**before, "deliveryState": "acknowledged", "acknowledgedAt": self.service.clock()}
        if not await self.storage.transact(checks={key: before, pending_key: pointer},
                writes={key: after, pending_key: None}):
            raise ManagementConflictError("Completion delivery changed. Retry acknowledgement.")
        return {"receiptId": ident, "acknowledged": True}
