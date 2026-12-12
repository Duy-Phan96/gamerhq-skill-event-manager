"""Internal Appreciation receipt, statistics and durable outbox primitives.

Not exposed by the Skill. Trusted Host integration and reviewed eligibility /
activation policy are required before calling this module in production.
All keys use the existing tenant-scoped Event Manager atomic store.
"""
from collections.abc import Mapping
from hashlib import sha256
import re

from skill_runtime import ManagementConflictError

from .direct_invites import canonical_member
from .presence import QUALIFIED_SECONDS, presence_key, totals
from .completion import _native
from .voice_lifecycle import voice_members

RECEIPT = "thanks.v1:"
PENDING = "thanks-pending.v1:"
STATS = "thanks-stats.v1:"
PAIR = "thanks-pair.v1:"
HEX = re.compile(r"[0-9a-f]{64}")
EMPTY_STATS = {"given": 0, "received": 0, "distinctRecipients": 0, "distinctGivers": 0}


def _id(*parts):
    return sha256(":".join(map(str, parts)).encode()).hexdigest()


def _receipt_id(value):
    if not isinstance(value, str) or not HEX.fullmatch(value):
        raise ValueError("Invalid appreciation receipt.")
    return value


class AppreciationLedger:
    def __init__(self, service, *, guild):
        if type(guild) is not int or not 0 < guild < 2**64:
            raise PermissionError("Trusted guild scope required.")
        self.service = service
        self.storage = service.storage
        self.guild = guild

    async def accept(self, *, event_id, start_at, giver, recipient, epoch,
                     event_revision, occurrence_revision, verified_humans):
        """One recipient per atomic commit; callers can retry a partial batch.

        verified_humans is an internal trusted Host assertion, never a user
        payload. Current conservative candidate policy requires both humans
        authorized for the occurrence and positive recipient presence, giver
        >=60 minutes, active native session within scheduled bounds.
        Post-completion/cancellation and other edge policies are NOT enabled.
        """
        if (not canonical_member(giver) or not canonical_member(recipient)
                or giver == recipient or giver not in verified_humans
                or recipient not in verified_humans):
            raise PermissionError("Invalid appreciation participants.")
        if (not all(type(v) is int and 0 < v < 2**63 for v in
                    (start_at, epoch, event_revision, occurrence_revision))
                or start_at < epoch):
            raise ValueError("Invalid appreciation policy or occurrence.")
        event_key = self.service.key(event_id)
        occurrence = f"{event_id}:{start_at}"
        ident = _id(self.guild, occurrence, giver, recipient)
        key = RECEIPT + ident
        prior = await self.storage.get(key)
        if prior is not None:
            evidence = prior["evidence"]
            if (evidence["guildId"] != self.guild or evidence["receiptId"] != ident
                    or evidence["occurrenceId"] != occurrence
                    or evidence["giverId"] != giver or evidence["recipientId"] != recipient):
                raise ManagementConflictError("Appreciation identity cannot be verified.")
            return {"receiptId": ident, "accepted": False, "duplicate": True}
        event = await self.service.get(event_id)
        row_key = "occurrence.v2:" + occurrence
        row = await self.storage.get(row_key)
        now = self.service.clock()
        if (not row or row.get("id") != occurrence or row.get("startAt") != start_at
                or not _native(event, row) or event["status"] != "active"
                or row["status"] != "active" or not event["config"]["voiceEnabled"]):
            raise PermissionError("Appreciation is unavailable for this occurrence.")
        if event["revision"] != event_revision or row["revision"] != occurrence_revision:
            raise ManagementConflictError("Occurrence authority changed.")
        duration = row.get("configSnapshot", event["config"])["durationMinutes"]
        if type(duration) is not int or not 1 <= duration <= 1440 or not start_at <= now <= start_at + duration * 60:
            raise PermissionError("Appreciation outside reviewed occurrence bounds.")
        allowed = voice_members(event, row)
        if int(giver) not in allowed or int(recipient) not in allowed:
            raise PermissionError("Appreciation participants no longer authorized.")
        g_presence, r_presence = presence_key(occurrence, giver), presence_key(occurrence, recipient)
        g_record, r_record = await self.storage.get(g_presence), await self.storage.get(r_presence)
        if (not g_record or not r_record or g_record.get("epoch") != epoch
                or r_record.get("epoch") != epoch
                or totals(g_record)["seconds"] < QUALIFIED_SECONDS
                or totals(r_record)["seconds"] <= 0):
            raise PermissionError("Confirmed occurrence attendance is insufficient.")
        g_key, r_key = STATS + giver, STATS + recipient
        g_before, r_before = await self.storage.get(g_key), await self.storage.get(r_key)
        pair_key, pending_key = PAIR + _id(giver, recipient), PENDING + ident
        pair = await self.storage.get(pair_key)
        g_after, r_after = dict(g_before or EMPTY_STATS), dict(r_before or EMPTY_STATS)
        g_after["given"] += 1
        r_after["received"] += 1
        if pair is None:
            g_after["distinctRecipients"] += 1
            r_after["distinctGivers"] += 1
        evidence = {"receiptId": ident, "guildId": self.guild, "occurrenceId": occurrence,
                    "giverId": giver, "recipientId": recipient, "acceptedAt": now, "epoch": epoch}
        record = {"evidence": evidence, "deliveryState": "pending"}
        checks = {key: None, pending_key: None, event_key: event, row_key: row,
                  "effect.v1:" + event_id: None, g_presence: g_record, r_presence: r_record,
                  g_key: g_before, r_key: r_before, pair_key: pair}
        writes = {key: record, pending_key: {"receiptId": ident},
                  g_key: g_after, r_key: r_after, pair_key: {"exists": True}}
        if not await self.storage.transact(checks=checks, writes=writes):
            raise ManagementConflictError("Appreciation changed. Retry recipient.")
        return {"receiptId": ident, "accepted": True, "duplicate": False}

    async def stats(self, member):
        """Internal projection; future member route must bind actor identity."""
        if not canonical_member(member):
            raise ValueError("Invalid member.")
        raw = await self.storage.get(STATS + member)
        if raw is None:
            return dict(EMPTY_STATS)
        if not isinstance(raw, Mapping):
            raise ValueError("Invalid appreciation statistics.")
        # Project only the four reviewed counters. Never return storage
        # records verbatim or leak future relationship/receipt metadata.
        result = {key: raw.get(key) for key in EMPTY_STATS}
        if (any(type(value) is not int or not 0 <= value < 2**63 for value in result.values())
                or result["distinctRecipients"] > result["given"]
                or result["distinctGivers"] > result["received"]):
            raise ValueError("Invalid appreciation statistics.")
        return result

    async def pending(self, *, after="", limit=10):
        if type(limit) is not int or not 1 <= limit <= 25:
            raise ValueError("Invalid pending page size.")
        if after:
            _receipt_id(after)
        keys = await self.storage.list_keys(prefix=PENDING, after=PENDING + after if after else "", limit=limit+1)
        evidence = []
        for key in keys[:limit]:
            ident = _receipt_id(key.removeprefix(PENDING))
            record = await self.storage.get(RECEIPT + ident)
            if record and record["deliveryState"] == "acknowledged":
                continue
            if (not record or record["deliveryState"] != "pending"
                    or record["evidence"]["receiptId"] != ident
                    or record["evidence"]["guildId"] != self.guild):
                raise ManagementConflictError("Appreciation delivery cannot be verified.")
            evidence.append(record["evidence"])
        return {"receipts": evidence,
                "nextCursor": keys[limit-1].removeprefix(PENDING) if len(keys) > limit else None}

    async def acknowledge(self, receipt_id, *, terminal):
        """Only trusted delivery may acknowledge a verified terminal result.

        No actor-facing route; transient errors keep the durable pending key.
        """
        ident = _receipt_id(receipt_id)
        if terminal not in ("awarded", "capped", "duplicate"):
            raise ValueError("A verified terminal XP result is required.")
        key, pending_key = RECEIPT + ident, PENDING + ident
        before = await self.storage.get(key)
        if not before or before["evidence"]["guildId"] != self.guild:
            raise ValueError("Appreciation receipt unavailable.")
        if before["deliveryState"] == "acknowledged":
            return True
        pointer = await self.storage.get(pending_key)
        if before["deliveryState"] != "pending" or pointer != {"receiptId": ident}:
            raise ManagementConflictError("Appreciation delivery cannot be verified.")
        after = {**before, "deliveryState": "acknowledged", "terminal": terminal,
                 "acknowledgedAt": self.service.clock()}
        if not await self.storage.transact(checks={key: before, pending_key: pointer},
                writes={key: after, pending_key: None}):
            raise ManagementConflictError("Appreciation delivery changed. Retry acknowledgement.")
        return True


async def private_appreciation_stats(ctx, payload, *, verified_human_id):
    """Unregistered internal member projection; not a public management API.

    The Host must verify current non-bot membership and bind the tenant and
    actor. Event Manager has no member-read capability; this explicit internal
    assertion must never be accepted from a browser or member payload.
    """
    actor = getattr(ctx, "actor_id", None)
    guild = getattr(ctx, "guild_id", None)
    if (type(actor) is not int or not 0 < actor < 2**64
            or type(verified_human_id) is not int or verified_human_id != actor
            or type(guild) is not int or not 0 < guild < 2**64):
        raise PermissionError("Trusted current human actor and tenant required.")
    if not isinstance(payload, Mapping) or payload:
        raise ValueError("Only your own appreciation statistics are available.")
    from .service import EventService
    ledger = AppreciationLedger(EventService(ctx.storage), guild=guild)
    return await ledger.stats(str(actor))
