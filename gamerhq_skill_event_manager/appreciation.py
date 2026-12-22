"""Say Thanks receipts, statistics and durable delivery outbox (GamerHQ #511 R3/R4).

Every operation is a trusted Host operation (no actor). The Host binds the
tenant, proves the giver is the current Discord interaction user and that all
named members are current non-bot guild members. All keys use the existing
tenant-scoped Event Manager atomic store.

Policy (owner direction #511, V1):
- giver: at least 60 confirmed minutes in the occurrence's event voice;
- recipient: any confirmed presence in the same occurrence;
- available from the giver's 60th minute until THANKS_GRACE_SECONDS after the
  scheduled end; cancelled/deleted sessions are excluded;
- one thanks per giver, recipient and occurrence; self-thanks denied, mutual
  and repeated thanks across distinct occurrences allowed.
"""
from collections.abc import Mapping
from hashlib import sha256
import re

from skill_runtime import ManagementConflictError

from .completion import _native
from .direct_invites import canonical_member
from .presence import QUALIFIED_SECONDS, PresenceLedger, ends_at

RECEIPT = "thanks.v1:"
PENDING = "thanks-pending.v1:"
STATS = "thanks-stats.v1:"
PAIR = "thanks-pair.v1:"
HEX = re.compile(r"[0-9a-f]{64}")
EMPTY_STATS = {"given": 0, "received": 0, "distinctRecipients": 0, "distinctGivers": 0}
THANKS_GRACE_SECONDS = 2 * 3600
MAX_RECIPIENTS = 25
OPERATIONS = ("appreciation-authorities", "appreciation-presence", "appreciation-candidates",
              "appreciation-accept", "appreciation-pending", "appreciation-ack", "appreciation-stats")


def _id(*parts):
    return sha256(":".join(map(str, parts)).encode()).hexdigest()


def _receipt_id(value):
    if not isinstance(value, str) or not HEX.fullmatch(value):
        raise ValueError("Invalid appreciation receipt.")
    return value


def _positive(value):
    return type(value) is int and 0 < value < 2**63


class AppreciationLedger:
    def __init__(self, service, *, guild):
        if type(guild) is not int or not 0 < guild < 2**64:
            raise PermissionError("Trusted guild scope required.")
        self.service = service
        self.storage = service.storage
        self.guild = guild
        self.presence = PresenceLedger(service)

    async def occurrence(self, event_id, *, epoch, start_at=None):
        """The occurrence that currently accepts thanks, or None."""
        event = await self.service.get(event_id)
        if event.get("status") == "deleted" or not _native(event, {}):
            return event, None
        now = self.service.clock()
        best = None
        for row in await self.service.occurrences(event_id):
            if (row.get("status") not in ("active", "completed") or not _native(event, row)
                    or row["startAt"] < epoch or (start_at is not None and row["startAt"] != start_at)):
                continue
            if row["startAt"] <= now <= ends_at(event, row) + THANKS_GRACE_SECONDS:
                if best is None or row["startAt"] > best["startAt"]:
                    best = row
        return event, best

    async def candidates(self, *, event_id, giver, epoch):
        if not canonical_member(giver) or not _positive(epoch):
            raise ValueError("Invalid Say Thanks request.")
        event, row = await self.occurrence(event_id, epoch=epoch)
        if row is None:
            return {"eventId": event["id"], "available": False, "reason": "no-session",
                    "requiredSeconds": QUALIFIED_SECONDS, "giverSeconds": 0, "recipients": []}
        occurrence = row["id"]
        present = await self.presence.members(occurrence, epoch=epoch)
        revoked = set(event.get("revokedAccess", ()))
        giver_seconds = present.get(giver, 0)
        recipients = []
        for member in sorted(present, key=int):
            if member == giver or member in revoked:
                continue
            thanked = await self.storage.get(RECEIPT + _id(self.guild, occurrence, giver, member)) is not None
            recipients.append({"memberId": member, "thanked": thanked})
        qualified = giver_seconds >= QUALIFIED_SECONDS and giver not in revoked
        return {"eventId": event["id"], "name": event["config"].get("name", ""),
                "startAt": row["startAt"], "available": qualified,
                "reason": "ready" if qualified else "not-enough-time",
                "requiredSeconds": QUALIFIED_SECONDS, "giverSeconds": giver_seconds,
                "recipients": recipients[:100]}

    async def accept(self, *, event_id, start_at, giver, recipients, epoch, verified_humans):
        """Accept a batch; each recipient commits atomically on its own.

        verified_humans is the Host's assertion that these IDs are current
        non-bot guild members; never accepted from a user or browser payload.
        """
        if (not canonical_member(giver) or not _positive(start_at) or not _positive(epoch)
                or not isinstance(recipients, (list, tuple)) or not 1 <= len(recipients) <= MAX_RECIPIENTS
                or len(set(recipients)) != len(recipients)
                or not isinstance(verified_humans, (list, tuple, set, frozenset))):
            raise ValueError("Invalid Say Thanks request.")
        humans = set(verified_humans)
        results = []
        for recipient in recipients:
            try:
                results.append(await self._accept_one(event_id, start_at, giver, recipient, epoch, humans))
            except (PermissionError, ValueError) as error:
                results.append({"recipientId": recipient if isinstance(recipient, str) else "",
                                "accepted": False, "duplicate": False, "error": str(error)})
        return {"results": results}

    async def _accept_one(self, event_id, start_at, giver, recipient, epoch, humans):
        if (not canonical_member(recipient) or giver == recipient
                or giver not in humans or recipient not in humans):
            raise PermissionError("You cannot thank this member.")
        event, row = await self.occurrence(event_id, epoch=epoch, start_at=start_at)
        if row is None:
            raise PermissionError("Say Thanks is not available for this session anymore.")
        occurrence = row["id"]
        ident = _id(self.guild, occurrence, giver, recipient)
        key = RECEIPT + ident
        prior = await self.storage.get(key)
        if prior is not None:
            evidence = prior["evidence"]
            if (evidence["guildId"] != self.guild or evidence["receiptId"] != ident
                    or evidence["giverId"] != giver or evidence["recipientId"] != recipient):
                raise ManagementConflictError("Appreciation identity cannot be verified.")
            return {"recipientId": recipient, "receiptId": ident, "accepted": False, "duplicate": True}
        revoked = set(event.get("revokedAccess", ()))
        if giver in revoked or recipient in revoked:
            raise PermissionError("You cannot thank this member.")
        from .presence import presence_key
        g_presence = presence_key(occurrence, giver)
        r_presence = presence_key(occurrence, recipient)
        g_record, r_record = await self.storage.get(g_presence), await self.storage.get(r_presence)
        g_seconds = (await self.presence.read(occurrence=occurrence, member=giver, epoch=epoch))["seconds"]
        r_seconds = (await self.presence.read(occurrence=occurrence, member=recipient, epoch=epoch))["seconds"]
        if g_seconds < QUALIFIED_SECONDS:
            raise PermissionError("You need 60 minutes in this session's voice first.")
        if r_seconds <= 0:
            raise PermissionError("This member was not in this session's voice.")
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
        now = self.service.clock()
        evidence = {"receiptId": ident, "guildId": self.guild, "occurrenceId": occurrence,
                    "giverId": giver, "recipientId": recipient, "acceptedAt": now, "epoch": epoch}
        record = {"evidence": evidence, "deliveryState": "pending"}
        row_key = "occurrence.v2:" + occurrence
        checks = {key: None, pending_key: None, row_key: row, g_presence: g_record, r_presence: r_record,
                  g_key: g_before, r_key: r_before, pair_key: pair}
        writes = {key: record, pending_key: {"receiptId": ident},
                  g_key: g_after, r_key: r_after, pair_key: {"exists": True}}
        if not await self.storage.transact(checks=checks, writes=writes):
            raise ManagementConflictError("Appreciation changed. Retry recipient.")
        return {"recipientId": recipient, "receiptId": ident, "accepted": True, "duplicate": False}

    async def stats(self, member):
        if not canonical_member(member):
            raise ValueError("Invalid member.")
        raw = await self.storage.get(STATS + member)
        if raw is None:
            return dict(EMPTY_STATS)
        if not isinstance(raw, Mapping):
            raise ValueError("Invalid appreciation statistics.")
        # Project only the four reviewed counters.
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
        """Only trusted delivery may acknowledge a verified terminal result."""
        ident = _receipt_id(receipt_id)
        if terminal not in ("awarded", "capped", "duplicate", "recorded"):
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


def _require(payload, fields, optional=()):
    if (not isinstance(payload, Mapping) or not set(fields) <= set(payload)
            or not set(payload) <= set(fields) | set(optional)):
        raise ValueError("Use only the reviewed Say Thanks fields.")
    return payload


async def handle(ctx, service, op, payload):
    """Trusted Host-only Say Thanks contracts (event-manager.appreciation-*)."""
    guild = getattr(ctx, "guild_id", None)
    if getattr(ctx, "actor_id", None) is not None:
        raise PermissionError("Say Thanks delivery is a trusted Host operation.")
    ledger = AppreciationLedger(service, guild=guild)
    if op == "appreciation-authorities":
        _require(payload, ("epoch",), ("places",))
        return await ledger.presence.authorities(epoch=payload["epoch"], places=payload.get("places"))
    if op == "appreciation-presence":
        p = _require(payload, ("eventId", "startAt", "memberId", "channelId", "eventRevision",
                               "revision", "observedFrom", "observedUntil", "epoch"), ("fixedPlace",))
        if p.get("fixedPlace", False) not in (True, False):
            raise ValueError("Use only the reviewed Say Thanks fields.")
        return await ledger.presence.record(
            event_id=p["eventId"], start_at=p["startAt"], member=p["memberId"], channel_id=p["channelId"],
            event_revision=p["eventRevision"], occurrence_revision=p["revision"],
            observed_from=p["observedFrom"], observed_until=p["observedUntil"], epoch=p["epoch"],
            fixed_place=p.get("fixedPlace", False))
    if op == "appreciation-candidates":
        p = _require(payload, ("eventId", "giverId", "epoch"))
        return await ledger.candidates(event_id=p["eventId"], giver=p["giverId"], epoch=p["epoch"])
    if op == "appreciation-accept":
        p = _require(payload, ("eventId", "startAt", "giverId", "recipientIds", "epoch", "verifiedHumans"))
        return await ledger.accept(event_id=p["eventId"], start_at=p["startAt"], giver=p["giverId"],
                                   recipients=list(p["recipientIds"]), epoch=p["epoch"],
                                   verified_humans=list(p["verifiedHumans"]))
    if op == "appreciation-pending":
        p = _require(payload, ("after", "limit", "epoch"))
        return await ledger.pending(after=p["after"], limit=p["limit"])
    if op == "appreciation-ack":
        p = _require(payload, ("receiptId", "epoch", "terminal"))
        await ledger.acknowledge(p["receiptId"], terminal=p["terminal"])
        return {"receiptId": p["receiptId"], "acknowledged": True}
    if op == "appreciation-stats":
        p = _require(payload, ("memberId",))
        return await ledger.stats(p["memberId"])
    raise ValueError("Unsupported Say Thanks operation.")
