"""Synthetic read-only legacy completion audit regression tests."""
import asyncio
from copy import deepcopy

import pytest

from gamerhq_skill_event_manager.completion import RECEIPT, PENDING
from gamerhq_skill_event_manager.completion_cutover_review import inspect_legacy_completion

EPOCH = 1790000000
NOW = EPOCH + 86400


class ReadOnlyStore:
    def __init__(self):
        self.data = {}
        self.reads = 0

    async def get(self, key):
        self.reads += 1
        return deepcopy(self.data.get(key))

    async def list_keys(self, *, prefix, after, limit):
        self.reads += 1
        return tuple(sorted(k for k in self.data if k.startswith(prefix) and k > after)[:limit])


def seed(store, event_id, start, *, state="pending", guild=1):
    ident = f"{event_id}:{start}"
    record = {"evidence": {"receiptId": ident, "guildId": guild, "eventId": event_id,
        "startAt": start, "completedAt": start+3600, "status": "completed",
        "attendance": ["11", "22"], "confirmedHostId": "11", "official": True},
        "confirmedBy": "11", "confirmedAt": start+3601, "deliveryState": state}
    if state == "pending":
        store.data[PENDING+ident] = {"receiptId": ident}
    else:
        record["acknowledgedAt"] = start+3602
    store.data[RECEIPT+ident] = record
    return ident


def audit(store, **changes):
    return asyncio.run(inspect_legacy_completion(store, **{
        "guild_id": 1, "epoch": EPOCH, "now": NOW, "quiesced": True, **changes}))


def test_pre_epoch_uses_start_not_completion_and_never_approves():
    store = ReadOnlyStore()
    seed(store, "old", EPOCH-10, state="acknowledged")
    before = deepcopy(store.data)
    report = audit(store)
    assert report["state"] == "review-required"
    assert report["scanComplete"]
    assert report["counts"]["legacyAcknowledged"] == 1
    assert not report["blockers"]
    assert store.data == before
    assert "old:" not in repr(report)
    assert "attendance" not in repr(report)


def test_pending_and_acknowledged_post_epoch_both_block():
    store = ReadOnlyStore()
    seed(store, "old-pending", EPOCH-10)
    seed(store, "new-pending", EPOCH)
    seed(store, "new-ack", EPOCH+1, state="acknowledged")
    before = deepcopy(store.data)
    report = audit(store)
    assert report["state"] == "blocked"
    assert report["scanComplete"]
    assert report["counts"] == {"scannedKeys": 5, "legacyPending": 1,
        "legacyAcknowledged": 0, "postEpochPending": 1, "postEpochAcknowledged": 1,
        "inconsistentReceipts": 0, "inconsistentPointers": 0}
    assert set(report["blockers"]) == {"legacy-delivery-unreconciled", "post-epoch-legacy-receipt"}
    assert store.data == before


def test_orphan_pointer_missing_pointer_and_ack_pointer_fail_closed():
    store = ReadOnlyStore()
    ident = seed(store, "missing", EPOCH-10)
    store.data.pop(PENDING+ident)
    ident = seed(store, "acked", EPOCH-11, state="acknowledged")
    store.data[PENDING+ident] = {"receiptId": ident}
    store.data[PENDING+"orphan:1789999999"] = {"receiptId": "orphan:1789999999"}
    report = audit(store)
    assert report["counts"]["inconsistentReceipts"] == 2
    assert report["counts"]["inconsistentPointers"] == 2
    assert "completion-state-inconsistent" in report["blockers"]


@pytest.mark.parametrize("changes", [
    {"guildId": 2}, {"guildId": True}, {"receiptId": "foreign:1"},
    {"startAt": EPOCH+1}, {"status": "cancelled"}, {"official": "true"},
    {"attendance": []}, {"attendance": ["11", "11"]}, {"attendance": ["011"]},
    {"confirmedHostId": "22"}, {"completedAt": NOW+1},
    {"extra": "unexpected"},
])
def test_invalid_receipt_evidence_is_never_clean(changes):
    store = ReadOnlyStore()
    ident = seed(store, "invalid", EPOCH)
    store.data[RECEIPT+ident]["evidence"].update(changes)
    before = deepcopy(store.data)
    report = audit(store)
    assert report["state"] == "blocked"
    assert report["counts"]["inconsistentReceipts"] == 1
    assert report["counts"]["inconsistentPointers"] == 1
    assert store.data == before


def test_invalid_ack_time_and_malformed_keys():
    store = ReadOnlyStore()
    ident = seed(store, "invalid", EPOCH-10, state="acknowledged")
    store.data[RECEIPT+ident]["acknowledgedAt"] = EPOCH-1
    store.data[RECEIPT+"malformed"] = {}
    store.data[PENDING+"malformed"] = {}
    report = audit(store)
    assert report["counts"]["inconsistentReceipts"] == 2
    assert report["counts"]["inconsistentPointers"] == 1


def test_exact_budget_and_multiple_pages_and_unfinished_scan():
    store = ReadOnlyStore()
    for i in range(60):
        seed(store, f"legacy-{i}", EPOCH-100-i, state="acknowledged")
    complete = audit(store, max_keys=60)
    assert complete["counts"]["legacyAcknowledged"] == 60
    assert complete["scanComplete"]
    assert complete["state"] == "review-required"
    blocked = audit(store, max_keys=59)
    assert blocked["state"] == "blocked"
    assert not blocked["scanComplete"]
    assert "scan-budget-exhausted" in blocked["blockers"]
    # A pointer in the other namespace must also fit in the budget.
    seed(store, "pending", EPOCH-1000)
    assert not audit(store, max_keys=61)["scanComplete"]
    assert audit(store, max_keys=62)["scanComplete"]


def test_no_snapshot_no_reads_and_invalid_inputs_fail_closed():
    store = ReadOnlyStore()
    assert audit(store, quiesced=False)["blockers"] == ("snapshot-not-quiesced",)
    assert store.reads == 0
    for changes in ({"epoch": None}, {"epoch": NOW+1}, {"max_keys": True}, {"max_keys": 0}):
        with pytest.raises(ValueError):
            audit(store, **changes)
    with pytest.raises(PermissionError):
        audit(store, guild_id=True)


def test_read_failure_and_invalid_pagination_cannot_return_success():
    class Broken(ReadOnlyStore):
        async def list_keys(self, **kwargs):
            raise OSError("fixture failure")

    class Foreign(ReadOnlyStore):
        async def list_keys(self, **kwargs):
            return ("unexpected:1",)

    with pytest.raises(OSError):
        audit(Broken())
    with pytest.raises(ValueError):
        audit(Foreign())


def test_independent_tenant_snapshots_and_unrelated_keys():
    first, second = ReadOnlyStore(), ReadOnlyStore()
    seed(first, "same", EPOCH, guild=1)
    seed(second, "same", EPOCH-1, guild=2, state="acknowledged")
    first.data["thanks.v1:fixture"] = {"private": True}
    assert audit(first)["counts"]["scannedKeys"] == 2
    other = audit(second, guild_id=2)
    assert other["state"] == "review-required"
    assert other["counts"]["legacyAcknowledged"] == 1
    assert audit(second, guild_id=1)["state"] == "blocked"
