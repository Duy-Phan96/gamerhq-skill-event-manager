"""Unregistered, read-only review of legacy completion before #511 activation.

Caller must provide the existing tenant-scoped Skill storage from a verified,
quiesced snapshot. No live scan, migration, deletion, acknowledgement or grant
of activation authority. Counts only: never return member/occurrence records.
"""
from collections.abc import Mapping

from .completion import RECEIPT, PENDING, IDENTITY, _canonical_member, _identity

MAX_SCAN_KEYS = 10000
PAGE_SIZE = 25
MAX_TIMESTAMP = 4_102_444_800
EVIDENCE_FIELDS = {"receiptId", "guildId", "eventId", "startAt", "completedAt",
                   "status", "attendance", "confirmedHostId", "official"}


def _timestamp(value):
    return type(value) is int and 0 < value <= MAX_TIMESTAMP


def _ident(key, prefix):
    if not isinstance(key, str) or not key.startswith(prefix):
        return None
    ident = key[len(prefix):]
    return ident if IDENTITY.fullmatch(ident) else None


def _valid_receipt(record, ident, guild, now):
    if not isinstance(record, Mapping):
        return False
    evidence = record.get("evidence")
    if not isinstance(evidence, Mapping) or set(evidence) != EVIDENCE_FIELDS:
        return False
    event_id, start = ident.rsplit(":", 1)
    if (evidence["receiptId"] != ident or evidence["eventId"] != event_id
            or not _identity(evidence["guildId"]) or evidence["guildId"] != guild
            or not _timestamp(evidence["startAt"]) or evidence["startAt"] != int(start)
            or not _timestamp(evidence["completedAt"])
            or not evidence["startAt"] < evidence["completedAt"] <= now
            or evidence["status"] != "completed" or type(evidence["official"]) is not bool
            or not _canonical_member(record.get("confirmedBy"))
            or not _timestamp(record.get("confirmedAt"))
            or not evidence["completedAt"] <= record["confirmedAt"] <= now):
        return False
    members = evidence["attendance"]
    if (not isinstance(members, (list, tuple)) or not 1 <= len(members) <= 500
            or any(not _canonical_member(member) for member in members)
            or len(set(members)) != len(members)):
        return False
    host = evidence["confirmedHostId"]
    if host is not None and (not _canonical_member(host)
                             or host != record["confirmedBy"] or host not in members):
        return False
    state = record.get("deliveryState")
    if state == "pending":
        return "acknowledgedAt" not in record
    if state == "acknowledged":
        return (_timestamp(record.get("acknowledgedAt"))
                and record["confirmedAt"] <= record["acknowledgedAt"] <= now)
    return False


async def inspect_legacy_completion(storage, *, guild_id, epoch, now, quiesced=False,
                                    max_keys=MAX_SCAN_KEYS):
    """Bounded aggregate audit, not a deployment gate or a public API.

    Read both receipt and pointer namespaces. Pending pre-epoch work is
    reported separately for reconciliation. Even acknowledged post-epoch
    receipts are conflicts: a manual receipt may cover a different roster
    than the proposed duration-qualified path.
    """
    if not _identity(guild_id):
        raise PermissionError("Trusted tenant scope required.")
    if (not _timestamp(now) or not _timestamp(epoch) or epoch > now
            or type(max_keys) is not int or not 1 <= max_keys <= MAX_SCAN_KEYS
            or type(quiesced) is not bool):
        raise ValueError("Invalid completion audit parameters.")
    counts = dict.fromkeys(("scannedKeys", "legacyPending", "legacyAcknowledged",
                           "postEpochPending", "postEpochAcknowledged",
                           "inconsistentReceipts", "inconsistentPointers"), 0)
    if quiesced is not True:
        return {"state": "blocked", "scanComplete": False, "counts": counts,
                "blockers": ("snapshot-not-quiesced",)}

    async def scan(prefix, inspect):
        after = ""
        while True:
            # One extra key proves incompleteness when the shared budget is
            # exhausted; an exactly-full scan may still finish.
            remaining = max_keys - counts["scannedKeys"]
            limit = min(PAGE_SIZE, remaining + 1)
            keys = await storage.list_keys(prefix=prefix, after=after, limit=limit)
            if (not isinstance(keys, (list, tuple)) or len(keys) > limit
                    or any(not isinstance(key, str) or not key.startswith(prefix) for key in keys)
                    or tuple(keys) != tuple(sorted(set(keys)))
                    or any(key <= after for key in keys)):
                raise ValueError("Completion audit storage pagination is invalid.")
            if len(keys) > remaining:
                return False
            for key in keys:
                counts["scannedKeys"] += 1
                await inspect(key)
            if len(keys) < limit:
                return True
            after = keys[-1]

    async def receipt(key):
        ident = _ident(key, RECEIPT)
        record = await storage.get(key)
        if ident is None or not _valid_receipt(record, ident, guild_id, now):
            counts["inconsistentReceipts"] += 1
            return
        state = record["deliveryState"]
        after_epoch = record["evidence"]["startAt"] >= epoch
        field = ("postEpoch" if after_epoch else "legacy") + (
            "Pending" if state == "pending" else "Acknowledged")
        counts[field] += 1
        pointer = await storage.get(PENDING + ident)
        if (state == "pending" and pointer != {"receiptId": ident}
                or state == "acknowledged" and pointer is not None):
            counts["inconsistentReceipts"] += 1

    async def pointer(key):
        ident = _ident(key, PENDING)
        value = await storage.get(key)
        if ident is None or value != {"receiptId": ident}:
            counts["inconsistentPointers"] += 1
            return
        record = await storage.get(RECEIPT + ident)
        if (not _valid_receipt(record, ident, guild_id, now)
                or record["deliveryState"] != "pending"):
            counts["inconsistentPointers"] += 1

    # No read failures or partial enumeration may produce a clean result.
    complete = await scan(RECEIPT, receipt)
    if complete:
        complete = await scan(PENDING, pointer)
    blockers = []
    if not complete:
        blockers.append("scan-budget-exhausted")
    if counts["inconsistentReceipts"] or counts["inconsistentPointers"]:
        blockers.append("completion-state-inconsistent")
    if counts["legacyPending"]:
        blockers.append("legacy-delivery-unreconciled")
    if counts["postEpochPending"] or counts["postEpochAcknowledged"]:
        blockers.append("post-epoch-legacy-receipt")
    return {"state": "blocked" if blockers else "review-required",
            "scanComplete": complete, "counts": counts, "blockers": tuple(blockers)}
