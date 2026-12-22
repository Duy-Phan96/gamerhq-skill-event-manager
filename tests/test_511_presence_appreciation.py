"""Offline tests for Say Thanks presence, receipts and delivery (GamerHQ #511 R3/R4)."""
import asyncio
from copy import deepcopy
from functools import wraps
from types import SimpleNamespace

import pytest
from skill_runtime import ManagementConflictError

from gamerhq_skill_event_manager import appreciation
from gamerhq_skill_event_manager.appreciation import AppreciationLedger, THANKS_GRACE_SECONDS
from gamerhq_skill_event_manager.presence import PresenceLedger
from gamerhq_skill_event_manager.service import EventService
from gamerhq_skill_event_manager.skill import EventManagerSkill, OPERATIONS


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
OCC = f"test:{START}"


class Clock:
    def __init__(self, now):
        self.now = now

    def __call__(self):
        return self.now


def fixture(*, guild=123, duration=120):
    store = Store()
    clock = Clock(START + 7100)
    event = {"id": "test", "status": "active", "revision": 1,
             "members": ["11", "22", "33"], "ownerId": "11",
             "config": {"name": "Raid night", "voiceEnabled": True, "durationMinutes": duration}}
    row = {"id": OCC, "startAt": START, "status": "active", "revision": 1,
           "participants": ["11", "22", "33"]}
    store.data["event.v2:test"] = event
    store.data["occurrence.v2:" + OCC] = row
    store.data["event-voice.v1:test"] = {"voice": {"resourceKey": "voice:test", "channelId": "55"},
                                         "pending": False, "joinGraceUntil": START}
    service = EventService(store, clock=clock)
    return store, clock, PresenceLedger(service), AppreciationLedger(service, guild=guild)


def observation(member="11", **changes):
    return {"event_id": "test", "start_at": START, "member": member, "channel_id": "55",
            "event_revision": 1, "occurrence_revision": 1, "observed_from": START,
            "observed_until": START + 60, "epoch": EPOCH, **changes}


async def qualify(presence, members=("11", "22", "33"), minutes=60):
    for member in members:
        for i in range(minutes):
            await presence.record(**observation(member, observed_from=START+i*60,
                                                observed_until=START+(i+1)*60))


def accept(giver="11", recipients=("22",), **changes):
    return {"event_id": "test", "start_at": START, "giver": giver, "recipients": list(recipients),
            "epoch": EPOCH, "verified_humans": ["11", "22", "33"], **changes}


@offline
async def test_presence_union_replay_and_channel_generation():
    store, _, presence, _ = fixture()
    assert await presence.record(**observation()) == {"seconds": 60, "hostedSeconds": 60}
    assert (await presence.record(**observation()))["seconds"] == 60
    await presence.record(**observation(observed_from=START+30, observed_until=START+90))
    await presence.record(**observation(observed_from=START+210, observed_until=START+270))
    store.data["event-voice.v1:test"]["voice"]["channelId"] = "66"
    with pytest.raises(ManagementConflictError):
        await presence.record(**observation(observed_from=START+270, observed_until=START+330))
    await presence.record(**observation(channel_id="66", observed_from=START+270, observed_until=START+330))
    assert await presence.read(occurrence=OCC, member="11", epoch=EPOCH) == {
        "seconds": 210, "hostedSeconds": 210}


@offline
@pytest.mark.parametrize("changes", [
    {"epoch": START+1}, {"epoch": 0}, {"observed_from": START-1},
    {"observed_until": START+61}, {"observed_from": START+7199, "observed_until": START+7259},
    {"member": "011"}, {"member": "999"}, {"channel_id": "00055"}, {"event_revision": 2},
    {"start_at": START + 86400},
])
async def test_invalid_observations_do_not_write(changes):
    store, clock, presence, _ = fixture()
    clock.now = START + 7300
    before = deepcopy(store.data)
    with pytest.raises((ValueError, PermissionError, ManagementConflictError)):
        await presence.record(**observation(**changes))
    assert store.data == before


@offline
async def test_presence_requires_active_session_voice_and_access():
    store, _, presence, _ = fixture()
    store.reject = True
    with pytest.raises(ManagementConflictError):
        await presence.record(**observation())
    store.data["event.v2:test"]["revokedAccess"] = ["11"]
    with pytest.raises(PermissionError):
        await presence.record(**observation())
    store.data["event.v2:test"]["revokedAccess"] = []
    store.data["event-voice.v1:test"]["pending"] = True
    with pytest.raises(PermissionError):
        await presence.record(**observation())
    store.data["event-voice.v1:test"]["pending"] = False
    store.data["occurrence.v2:" + OCC]["status"] = "scheduled"
    with pytest.raises(PermissionError):
        await presence.record(**observation())


@offline
async def test_authorities_list_only_active_voice_sessions():
    store, clock, presence, _ = fixture()
    result = await presence.authorities(epoch=EPOCH)
    assert result == {"occurrences": [{"eventId": "test", "startAt": START, "endAt": START + 7200,
        "channelId": "55", "eventRevision": 1, "revision": 1, "members": ["11", "22", "33"],
        "fixedPlace": False}]}
    assert (await presence.authorities(epoch=START + 1))["occurrences"] == []
    store.data["event-voice.v1:test"]["voice"] = None
    assert (await presence.authorities(epoch=EPOCH))["occurrences"] == []


@offline
async def test_thanks_threshold_duplicates_mutual_and_distinct_statistics():
    store, clock, presence, ledger = fixture()
    await qualify(presence, members=("22", "33"))
    await qualify(presence, members=("11",), minutes=59)
    denied = await ledger.accept(**accept())
    assert denied["results"][0]["accepted"] is False and "60 minutes" in denied["results"][0]["error"]
    await qualify(presence, members=("11",))
    candidates = await ledger.candidates(event_id="test", giver="11", epoch=EPOCH)
    assert candidates["available"] and candidates["giverSeconds"] == 3600
    assert [r["memberId"] for r in candidates["recipients"]] == ["22", "33"]
    result = await ledger.accept(**accept(recipients=("22", "33")))
    assert [r["accepted"] for r in result["results"]] == [True, True]
    again = await ledger.accept(**accept(recipients=("22",)))
    assert again["results"][0]["duplicate"] is True
    assert all(r["thanked"] for r in (await ledger.candidates(event_id="test", giver="11", epoch=EPOCH))["recipients"])
    mutual = await ledger.accept(**accept(giver="22", recipients=("11",)))
    assert mutual["results"][0]["accepted"]
    assert await ledger.stats("11") == {"given": 2, "received": 1, "distinctRecipients": 2, "distinctGivers": 1}
    assert await ledger.stats("22") == {"given": 1, "received": 1, "distinctRecipients": 1, "distinctGivers": 1}
    self_thanks = await ledger.accept(**accept(recipients=("11",)))
    assert self_thanks["results"][0]["accepted"] is False
    bot = await ledger.accept(**accept(recipients=("33",), verified_humans=["11", "22"]))
    assert bot["results"][0]["accepted"] is False


@offline
async def test_window_closes_after_grace_and_cancelled_sessions_are_excluded():
    store, clock, presence, ledger = fixture()
    await qualify(presence)
    store.data["occurrence.v2:" + OCC]["status"] = "completed"
    clock.now = START + 7200 + THANKS_GRACE_SECONDS
    assert (await ledger.accept(**accept()))["results"][0]["accepted"]
    clock.now += 1
    late = await ledger.accept(**accept(recipients=("33",)))
    assert late["results"][0]["accepted"] is False
    assert (await ledger.candidates(event_id="test", giver="11", epoch=EPOCH))["reason"] == "no-session"
    clock.now = START + 7100
    store.data["occurrence.v2:" + OCC]["status"] = "cancelled"
    assert (await ledger.accept(**accept(recipients=("33",))))["results"][0]["accepted"] is False


@offline
async def test_recipient_without_presence_and_atomic_retry():
    store, _, presence, ledger = fixture()
    await qualify(presence, members=("11",))
    assert (await ledger.accept(**accept()))["results"][0]["accepted"] is False
    await presence.record(**observation("22"))
    store.reject = True
    with pytest.raises(ManagementConflictError):
        await ledger.accept(**accept())
    assert not any(key.startswith("thanks") for key in store.data)
    assert (await ledger.accept(**accept()))["results"][0]["accepted"]


@offline
async def test_pending_ack_and_tenant_isolation():
    store, _, presence, ledger = fixture()
    await qualify(presence)
    await ledger.accept(**accept(recipients=("22", "33")))
    page = await ledger.pending(limit=1)
    assert len(page["receipts"]) == 1 and page["nextCursor"]
    first = page["receipts"][0]
    assert first["guildId"] == 123 and first["occurrenceId"] == OCC and first["epoch"] == EPOCH
    with pytest.raises(ValueError):
        await ledger.acknowledge(first["receiptId"], terminal="disabled")
    assert await ledger.acknowledge(first["receiptId"], terminal="awarded")
    assert await ledger.acknowledge(first["receiptId"], terminal="awarded")
    rest = await ledger.pending(limit=25)
    assert [r["receiptId"] for r in rest["receipts"]] != [first["receiptId"]]
    other = AppreciationLedger(ledger.service, guild=456)
    with pytest.raises(ManagementConflictError):
        await other.pending(limit=25)


@offline
async def test_fixed_place_counts_presence_without_managed_voice():
    store, _, presence, ledger = fixture()
    store.data["event.v2:test"]["config"]["voiceEnabled"] = False
    store.data["event-voice.v1:test"] = None
    assert (await presence.authorities(epoch=EPOCH))["occurrences"] == []
    result = await presence.authorities(epoch=EPOCH, places={"test": "77"})
    assert result["occurrences"][0]["channelId"] == "77"
    assert result["occurrences"][0]["fixedPlace"] is True
    with pytest.raises(PermissionError):
        await presence.record(**observation(channel_id="77"))
    assert (await presence.record(**observation(channel_id="77"), fixed_place=True))["seconds"] == 60
    for member in ("11", "22"):
        for i in range(60):
            await presence.record(**observation(member, channel_id="77", observed_from=START + i * 60,
                                                observed_until=START + (i + 1) * 60), fixed_place=True)
    assert (await ledger.accept(**accept()))["results"][0]["accepted"] is True


@offline
@pytest.mark.parametrize("places", [[], {"test": "abc"}, {"": "77"}, {"test": 77}])
async def test_invalid_fixed_places_are_rejected(places):
    _, _, presence, _ = fixture()
    with pytest.raises(ValueError):
        await presence.authorities(epoch=EPOCH, places=places)


@offline
async def test_fixed_place_contract_fields():
    store, _, presence, _ = fixture()
    ctx = SimpleNamespace(guild_id=123, actor_id=None, storage=store)
    found = await appreciation.handle(ctx, presence.service, "appreciation-authorities",
                                      {"epoch": EPOCH, "places": {"test": "77"}})
    assert found["occurrences"][0]["channelId"] == "77"
    payload = {"eventId": "test", "startAt": START, "memberId": "11", "channelId": "77", "eventRevision": 1,
               "revision": 1, "observedFrom": START, "observedUntil": START + 60, "epoch": EPOCH}
    with pytest.raises(ValueError):
        await appreciation.handle(ctx, presence.service, "appreciation-presence", {**payload, "fixedPlace": "yes"})
    assert (await appreciation.handle(ctx, presence.service, "appreciation-presence",
                                      {**payload, "fixedPlace": True}))["seconds"] == 60


@offline
async def test_contracts_are_registered_and_trusted_host_only():
    assert set(appreciation.OPERATIONS) <= set(OPERATIONS)
    exposed = {c.id for c in EventManagerSkill.manifest.management_apis.exposes}
    assert "event-manager.appreciation-accept.v1" in exposed
    store, _, presence, _ = fixture()
    service = presence.service
    ctx = SimpleNamespace(guild_id=123, actor_id=11, storage=store)
    with pytest.raises(PermissionError):
        await appreciation.handle(ctx, service, "appreciation-stats", {"memberId": "11"})
    ctx.actor_id = None
    assert await appreciation.handle(ctx, service, "appreciation-stats", {"memberId": "11"}) == {
        "given": 0, "received": 0, "distinctRecipients": 0, "distinctGivers": 0}
    with pytest.raises(ValueError):
        await appreciation.handle(ctx, service, "appreciation-stats", {"memberId": "11", "x": 1})


@offline
async def test_invalid_stored_counters_never_return_fabricated_totals():
    store, _, _, ledger = fixture()
    store.data["thanks-stats.v1:11"] = {"given": 1, "received": 0, "distinctRecipients": 2, "distinctGivers": 0}
    with pytest.raises(ValueError):
        await ledger.stats("11")
