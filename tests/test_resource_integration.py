import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock
from unittest.mock import patch

import pytest
from skill_runtime import ManagementConflictError

from gamerhq_skill_event_manager.import_v1 import build_import
from gamerhq_skill_event_manager.service import EventService
from gamerhq_skill_event_manager.skill import EventManagerSkill
from test_domain import config, timestamp
from test_import_v1 import snapshot
from test_service import Storage


def test_one_stable_area_for_multiple_occurrences_and_revision_safe_resource_effects():
    async def scenario():
        storage = Storage()
        service = EventService(storage, clock=lambda: timestamp("2030-01-06T00:00"))
        event = await service.create({**config().to_dict(), "members": ["10"], "ownerId": "10"})
        await service.materialize(event["id"])
        keys = []
        async def ensure(**kwargs):
            keys.append(kwargs["key"])
            with pytest.raises(ManagementConflictError):
                await service.update({**config().to_dict(), "eventId": event["id"], "revision": 1})
            return {"channelId": "100", "messageId": "200"}
        resources = SimpleNamespace(ensure_area=ensure)
        await service.reconcile(event["id"], resources)
        await service.reconcile(event["id"], resources)
        assert len(await service.occurrences(event["id"])) == 12
        assert keys == [event["resourceKey"], event["resourceKey"]]
        assert await storage.get("effect.v1:" + event["id"]) is None
        changed = await service.update({**config(name="Updated").to_dict(), "eventId": event["id"], "revision": 1})
        assert changed["chat"] == {"channelId": "100", "messageId": "200"}
        assert len((await service.history(event["id"]))["changes"]) == 1
    asyncio.run(scenario())


def test_legacy_finite_schedule_requires_explicit_conversion_and_keeps_original_seconds():
    async def scenario():
        plan = build_import(snapshot(), guild_id=1)
        storage = Storage()
        storage.data.update(plan["writes"])
        service = EventService(storage, clock=lambda: 1999999900)
        event = await service.get("series-7")
        times = service.schedule(event, after=1999999990, through=2000000000 + 60 * 86400)
        assert len(times) == 4 and times[0] == 2000000000
        payload = {**event["config"], "eventId": event["id"], "revision": 1, "localTime": "20:00"}
        with pytest.raises(ValueError, match="legacy"):
            await service.update(payload)
        updated = await service.update({**payload, "convertLegacySchedule": True})
        assert "legacyRecurrence" not in updated
    asyncio.run(scenario())


def test_voice_identity_is_occurrence_scoped_and_retired_only_through_host_port():
    async def scenario():
        now = timestamp("2030-01-07T18:50")
        service = EventService(Storage(), clock=lambda: now)
        event = await service.create({**config(voiceEnabled=True, autoEnroll=True).to_dict(), "members": ["10"], "ownerId": "10"})
        rows = await service.materialize(event["id"])
        first = rows[0]
        key = "voice:" + first["id"]
        resources = SimpleNamespace(ensure_area=AsyncMock(return_value={"channelId": "100", "messageId": "200"}),
            ensure_voice=AsyncMock(return_value={"channelId": "300", "resourceKey": key}),
            retire_voice=AsyncMock(return_value=True))
        await service.reconcile(event["id"], resources)
        resources.ensure_voice.assert_not_awaited()
        await service.join_voice(event["id"], resources, actor=10, start_at=first["startAt"],
                                 event_revision=event["revision"], occurrence_revision=first["revision"])
        await service.reconcile(event["id"], resources)
        assert resources.ensure_voice.await_args_list[0].kwargs["key"] == resources.ensure_voice.await_args_list[1].kwargs["key"]
        first = (await service.occurrences(event["id"]))[0]
        assert first["voice"] == {"channelId": "300", "resourceKey": key}
        active = await service.transition(event["id"], first["startAt"], "active", revision=first["revision"])
        await service.transition(event["id"], first["startAt"], "completed", revision=active["revision"], attendance=["10"])
        await service.reconcile(event["id"], resources)
        assert resources.retire_voice.await_args.kwargs["key"] == "voice:" + first["id"]
        assert (await service.occurrences(event["id"]))[0]["voice"] is None
    asyncio.run(scenario())


def test_disabling_chat_and_reminders_does_not_disable_temporary_voice():
    async def scenario():
        now = timestamp("2030-01-07T18:50")
        service = EventService(Storage(), clock=lambda: now)
        event = await service.create({**config(chatEnabled=False, voiceEnabled=True, remindersEnabled=False,
            voiceOpenLeadMinutes=5).to_dict(), "ownerId": "10"})
        first = (await service.materialize(event["id"]))[0]
        resources = SimpleNamespace(ensure_area=AsyncMock(),
            ensure_voice=AsyncMock(return_value={"channelId": "300", "resourceKey": "voice:" + first["id"]}))
        await service.reconcile(event["id"], resources)
        resources.ensure_voice.assert_not_awaited()
        now = timestamp("2030-01-07T18:55")
        await service.reconcile(event["id"], resources)
        resources.ensure_voice.assert_not_awaited()
        await service.join_voice(event["id"], resources, actor=10, start_at=first["startAt"],
                                 event_revision=event["revision"], occurrence_revision=first["revision"])
        resources.ensure_voice.assert_awaited_once()
        resources.ensure_area.assert_not_awaited()
    asyncio.run(scenario())


@pytest.mark.parametrize("status", ["paused", "deleted"])
def test_restart_retires_voice_and_only_deleted_native_area(status):
    async def scenario():
        start = timestamp("2030-01-07T18:50")
        storage = Storage()
        service = EventService(storage, clock=lambda: start)
        event = await service.create({**config(voiceEnabled=True).to_dict(), "ownerId": "10"})
        first = (await service.materialize(event["id"]))[0]
        first = await service.transition(event["id"], first["startAt"], "active", revision=1)
        resources = SimpleNamespace(ensure_area=AsyncMock(return_value={"channelId": "100"}),
            ensure_voice=AsyncMock(return_value={"channelId": "300", "resourceKey": "voice:" + first["id"]}),
            retire_voice=AsyncMock(return_value=True), retire_area=AsyncMock(return_value=True))
        await service.join_voice(event["id"], resources, actor=10, start_at=first["startAt"],
                                 event_revision=event["revision"], occurrence_revision=first["revision"])
        await service.reconcile(event["id"], resources)
        await service.set_status(event["id"], 1, status, retire_native=status == "deleted")
        resources.ensure_area.reset_mock()
        resources.ensure_voice.reset_mock()
        with patch("gamerhq_skill_event_manager.service.time.time", return_value=first["startAt"] + 86400):
            await EventManagerSkill().tick(SimpleNamespace(storage=storage, resources=resources), {})
        row = (await service.occurrences(event["id"]))[0]
        assert row["status"] == ("completed" if status == "paused" else "cancelled")
        assert row["voice"] is None
        resources.retire_voice.assert_awaited_once()
        resources.ensure_voice.assert_not_awaited()
        if status == "deleted":
            resources.retire_area.assert_awaited_once_with(key=event["resourceKey"])
            resources.ensure_area.assert_not_awaited()
            assert (await service.get(event["id"]))["areaRetired"]
            assert (await service.get(event["id"]))["chat"] is None
        else:
            resources.retire_area.assert_not_awaited()
            assert (await service.get(event["id"]))["chat"]["channelId"] == "100"
    asyncio.run(scenario())


def test_migrated_invitation_code_uses_trusted_actor_and_preserves_occurrence_scope():
    async def scenario():
        storage = Storage()
        storage.data.update(build_import(snapshot(), guild_id=1)["writes"])
        skill = EventManagerSkill()
        ctx = SimpleNamespace(storage=storage, actor_id=30)
        with patch("gamerhq_skill_event_manager.service.time.time", return_value=1999999900):
            result = await skill.handle(ctx, "join-code", {"code": "synthetic-fixture-code", "ownerId": "999"})
            assert result["startAt"] == 2000000000
            row = await storage.get("occurrence.v2:series-7:2000000000")
            assert row["participants"] == ["10", "30"]
            with pytest.raises(ValueError, match="unavailable"):
                await skill.handle(ctx, "join-code", {"code": "invalid"})
            ctx.actor_id = None
            with pytest.raises(ValueError, match="unavailable"):
                await skill.handle(ctx, "join-code", {"code": "synthetic-fixture-code"})
        with patch("gamerhq_skill_event_manager.service.time.time", return_value=2000100000):
            ctx.actor_id = 40
            with pytest.raises(ValueError, match="unavailable"):
                await skill.handle(ctx, "join-code", {"code": "synthetic-fixture-code"})
    asyncio.run(scenario())


def test_migrated_exclusion_cannot_be_bypassed_by_a_retained_invitation_code():
    async def scenario():
        source = snapshot()
        source["members"].append({"event_id": 12, "user_id": 30, "status": "excluded"})
        storage = Storage()
        storage.data.update(build_import(source, guild_id=1)["writes"])
        skill = EventManagerSkill()
        ctx = SimpleNamespace(storage=storage, actor_id=30)
        with patch("gamerhq_skill_event_manager.service.time.time", return_value=1999999900):
            with pytest.raises(ValueError, match="invitation"):
                await skill.handle(ctx, "join-code", {"code": "synthetic-fixture-code"})
            service = EventService(storage)
            event = await service.get("series-7")
            updated = await service.update({**event["config"], "eventId": event["id"],
                                            "revision": event["revision"], "invited": ["20", "30"]})
            with pytest.raises(ValueError, match="invitation"):
                await skill.handle(ctx, "join-code", {"code": "synthetic-fixture-code"})
            await service.respond_to_invitation(event["id"], "30", revision=updated["revision"], accept=True)
            await skill.handle(ctx, "join-code", {"code": "synthetic-fixture-code"})
            assert (await storage.get("occurrence.v2:series-7:2000000000"))["participants"] == ["10", "30"]
    asyncio.run(scenario())
