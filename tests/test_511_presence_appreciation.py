"""Offline tests for #511 internal, not activated domain primitives."""
import asyncio
from copy import deepcopy
from functools import wraps

import pytest
from skill_runtime import ManagementConflictError

from gamerhq_skill_event_manager.appreciation import AppreciationLedger
from gamerhq_skill_event_manager.presence import PresenceLedger
from gamerhq_skill_event_manager.service import EventService


def offline(test):
    @wraps(test)
    def run(*args, **kwargs):
        return asyncio.run(test(*args, **kwargs))
    return run


class Store:
    def __init__(self):
        self.data = {}
        self.reject = False

    async def get(self, key):
        return deepcopy(self.data.get(key))

    async def transact(self, *, checks, writes):
        if self.reject or any(self.data.get(k) != v for k, v in checks.items()):
            self.reject = False
            return False
        for key, value in writes.items():
            if value is None:
                self.data.pop(key, None)
            else:
                self.data[key] = deepcopy(value)
        return True

    async def list_keys(self, *, prefix, after, limit):
        return sorted(k for k in self.data if k.startswith(prefix) and k > after)[:limit]


START = 10000
EPOCH = 9000


def fixture(store=None, *, start=START, guild=123):
    store = store or Store()
    event = {"id": "test", "status": "active", "revision": 1,
             "members": ["11", "22", "33"], "ownerId": "11",
             "config": {"voiceEnabled": True, "durationMinutes": 120}}
    row = {"id": f"test:{start}", "startAt": start, "status": "active", "revision": 1,
           "participants": ["11", "22", "33"],
           "voice": {"resourceKey": f"voice:test:{start}", "channelId": "55"}}
    store.data["event.v2:test"] = event
    store.data["occurrence.v2:" + row["id"]] = row
    service = EventService(store, clock=lambda: start + 7100)
    return store, service, PresenceLedger(service), AppreciationLedger(service, guild=guild)


def observation(start=START, member="11", **changes):
    return {"event_id": "test", "start_at": start, "member": member, "channel_id": "55",
            "event_revision": 1, "occurrence_revision": 1, "observed_from": start,
            "observed_until": start + 60, "epoch": EPOCH, **changes}


async def qualify(presence, start=START, members=("11", "22", "33")):
    for member in members:
        for i in range(60):
            await presence.record(**observation(start, member, observed_from=start+i*60,
                                                 observed_until=start+(i+1)*60))


def thanks(start=START, giver="11", recipient="22", **changes):
    return {"event_id": "test", "start_at": start, "giver": giver, "recipient": recipient,
            "epoch": EPOCH, "event_revision": 1, "occurrence_revision": 1,
            "verified_humans": {"11", "22", "33"}, **changes}


@offline
async def test_union_gaps_replay_restart_generation_and_host_transfer():
    store, service, presence, _ = fixture()
    first = observation()
    assert await presence.record(**first) == {"seconds": 60, "hostedSeconds": 60}
    assert (await presence.record(**first))["seconds"] == 60
    await presence.record(**observation(observed_from=START+30, observed_until=START+90))
    # No credit for the 120 second gap or process restart.
    presence = PresenceLedger(service)
    await presence.record(**observation(observed_from=START+210, observed_until=START+270))
    row = store.data[f"occurrence.v2:test:{START}"]
    row["voice"]["channelId"] = "66"
    with pytest.raises(ManagementConflictError):
        await presence.record(**observation(observed_from=START+270, observed_until=START+330))
    event = store.data["event.v2:test"]
    event["ownerId"], event["revision"] = "22", 2
    await presence.record(**observation(channel_id="66", event_revision=2,
                                       observed_from=START+270, observed_until=START+330))
    await presence.record(**observation(member="22", channel_id="66", event_revision=2,
                                       observed_from=START+270, observed_until=START+330))
    assert await presence.read(event_id="test", start_at=START, member="11", epoch=EPOCH) == {
        "seconds": 210, "hostedSeconds": 150}
    assert await presence.read(event_id="test", start_at=START, member="22", epoch=EPOCH) == {
        "seconds": 60, "hostedSeconds": 60}
    assert (await presence.read(event_id="test", start_at=START+86400, member="11", epoch=EPOCH))["seconds"] == 0


@offline
@pytest.mark.parametrize("changes", [
    {"epoch": START+1}, {"epoch": 0}, {"observed_from": START-1},
    {"observed_until": START+61}, {"observed_from": START+7199, "observed_until": START+7200},
    {"member": "011"}, {"member": "999"}, {"channel_id": "00055"}, {"event_revision": 2},
])
async def test_invalid_observations_do_not_write(changes):
    store, _, presence, _ = fixture()
    before = deepcopy(store.data)
    with pytest.raises((ValueError, PermissionError, ManagementConflictError)):
        await presence.record(**observation(**changes))
    assert store.data == before


@offline
async def test_presence_conflict_and_revoked_access_fail_closed():
    store, _, presence, _ = fixture()
    store.reject = True
    with pytest.raises(ManagementConflictError):
        await presence.record(**observation())
    assert (await presence.read(event_id="test", start_at=START, member="11", epoch=EPOCH))["seconds"] == 0
    store.data["event.v2:test"]["revokedAccess"] = ["11"]
    with pytest.raises(PermissionError):
        await presence.record(**observation())


@offline
async def test_thanks_threshold_atomic_retry_duplicates_mutual_and_distinct_statistics():
    store, service, presence, ledger = fixture()
    await qualify(presence, members=("22", "33"))
    for i in range(59):
        await presence.record(**observation(observed_from=START+i*60, observed_until=START+(i+1)*60))
    await presence.record(**observation(observed_from=START+3540, observed_until=START+3599))
    with pytest.raises(PermissionError):
        await ledger.accept(**thanks())
    await presence.record(**observation(observed_from=START+3599, observed_until=START+3600))
    store.reject = True
    with pytest.raises(ManagementConflictError):
        await ledger.accept(**thanks())
    assert (await ledger.stats("11"))["given"] == 0
    assert (await ledger.pending())["receipts"] == []
    a = await ledger.accept(**thanks())
    assert a["accepted"]
    # Multi-select is an explicit sequence of individually atomic receipts.
    assert (await ledger.accept(**thanks(recipient="33")))["accepted"]
    ledger = AppreciationLedger(service, guild=123)
    assert (await ledger.accept(**thanks()))["duplicate"]
    assert (await ledger.accept(**thanks(giver="22", recipient="11")))["accepted"]
    assert await ledger.stats("11") == {"given": 2, "received": 1, "distinctRecipients": 2, "distinctGivers": 1}
    pending = await ledger.pending(limit=1)
    assert len(pending["receipts"]) == 1 and pending["nextCursor"]
    evidence = next(r for r in (await ledger.pending())["receipts"] if r["receiptId"] == a["receiptId"])
    assert evidence["acceptedAt"] == START+7100
    with pytest.raises(ValueError):
        await ledger.acknowledge(a["receiptId"], terminal="transient")
    store.reject = True
    with pytest.raises(ManagementConflictError):
        await ledger.acknowledge(a["receiptId"], terminal="capped")
    assert len((await ledger.pending())["receipts"]) == 3
    assert await ledger.acknowledge(a["receiptId"], terminal="capped")
    assert await ledger.acknowledge(a["receiptId"], terminal="capped")
    assert len((await ledger.pending())["receipts"]) == 2
    assert (await ledger.stats("11"))["given"] == 2
    # Recurrence permits the same directed pair; distinct counterpart count unchanged.
    _, _, second_presence, second_ledger = fixture(store, start=START+86400)
    await qualify(second_presence, start=START+86400)
    assert (await second_ledger.accept(**thanks(START+86400)))["accepted"]
    assert (await second_ledger.stats("11"))["given"] == 3
    assert (await second_ledger.stats("11"))["distinctRecipients"] == 2


@offline
async def test_invalid_recipient_cancellation_and_tenant_isolation():
    store, _, presence, ledger = fixture()
    await qualify(presence)
    before = deepcopy(store.data)
    for args in (thanks(recipient="11"), thanks(verified_humans={"11"}), thanks(recipient="999")):
        with pytest.raises(PermissionError):
            await ledger.accept(**args)
    assert store.data == before
    receipt = await ledger.accept(**thanks())
    other_store, _, other_presence, other = fixture(guild=456)
    assert (await other.stats("11"))["given"] == 0
    with pytest.raises(ValueError):
        await other.acknowledge(receipt["receiptId"], terminal="awarded")
    assert (await other_presence.read(event_id="test", start_at=START, member="11", epoch=EPOCH))["seconds"] == 0
    store.data[f"occurrence.v2:test:{START}"]["status"] = "cancelled"
    with pytest.raises(PermissionError):
        await ledger.accept(**thanks(recipient="33"))
