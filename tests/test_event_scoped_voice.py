"""Event-scoped voice regressions using the actual Skill service and storage seam."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from skill_runtime import ManagementConflictError

from gamerhq_skill_event_manager import create_skill
from gamerhq_skill_event_manager.service import EventService
from test_domain import config, timestamp
from test_service import Storage, run

NOW = timestamp("2030-01-06T00:00")


def context(storage, resources, actor=10, guild=1):
    return SimpleNamespace(storage=storage, resources=resources, actor_id=actor, guild_id=guild)


async def fixture(storage, clock):
    service = EventService(storage, clock=clock)
    event = await service.create({**config(startDate="2031-02-01", visibility="private",
        voiceEnabled=True).to_dict(), "ownerId": "10", "members": ["11"],
        "invited": ["20"], "requestId": "raid"}, direct_invites=True)
    port = SimpleNamespace(ensure_area=AsyncMock(return_value={
        "channelId": "100", "messageId": "200", "resourceKey": event["resourceKey"]}),
        ensure_voice=AsyncMock(return_value={"channelId": "300", "resourceKey": "voice:raid"}),
        retire_voice=AsyncMock(return_value=True))
    return service, event, port


def test_new_draft_defaults_voice_on_without_reminders():
    async def scenario():
        draft = (await create_skill().handle(context(Storage(), None), "describe", {}))["defaultDraft"]
        assert draft["voiceEnabled"] is True
        assert draft["remindersEnabled"] is False
    run(scenario)


def test_event_voice_no_occurrence_and_same_room_no_attendance_writes():
    async def scenario():
        storage = Storage()
        service, event, port = await fixture(storage, lambda: NOW)
        skill = create_skill()
        await service.reconcile("raid", port)
        assert not await service.occurrences("raid")
        port.ensure_voice.assert_not_awaited()
        before = await service.get("raid")
        payload = {"eventId": "raid", "eventRevision": event["revision"]}
        with patch("gamerhq_skill_event_manager.service.time.time", return_value=NOW):
            for actor in (None, True, 20, 40):
                with pytest.raises(PermissionError):
                    await skill.handle(context(storage, port, actor=actor), "event-voice-join", payload)
            with pytest.raises(PermissionError):
                await skill.handle(context(storage, port, guild=0), "event-voice-join", payload)
            with pytest.raises(ValueError):
                await skill.handle(context(Storage(), port, guild=2), "event-voice-join", payload)
            with pytest.raises(ManagementConflictError):
                await skill.handle(context(storage, port), "event-voice-join", {**payload, "eventRevision": 2})
            port.ensure_voice.assert_not_awaited()
            for actor in (10, 11):
                result = await skill.handle(context(storage, port, actor=actor), "event-voice-join", payload)
                assert result["resourceKey"] == "voice:raid"
                assert result["channelId"] == "300"
                assert "startAt" not in result
            assert port.ensure_voice.await_args.kwargs["member_ids"] == (10, 11)
            assert await service.get("raid") == before
            assert not await service.occurrences("raid")
            assert await storage.get("effect.v1:raid") is None
    run(scenario)


def test_grace_occupied_retention_empty_retire_restart_recreation():
    async def scenario():
        storage = Storage()
        now = NOW
        service, event, port = await fixture(storage, lambda: now)
        payload = {"eventId": "raid", "eventRevision": event["revision"]}
        skill = create_skill()
        with patch("gamerhq_skill_event_manager.service.time.time", side_effect=lambda: now):
            await skill.handle(context(storage, port), "event-voice-join", payload)
            now += 60
            service = EventService(storage, clock=lambda: now)
            await service.reconcile("raid", port)
            port.retire_voice.assert_not_awaited()
            chat = (await service.get("raid"))["chat"]
            now += 61
            port.retire_voice.return_value = False
            await service.reconcile("raid", port)
            assert (await storage.get("event-voice.v1:raid"))["voice"]["channelId"] == "300"
            port.retire_voice.return_value = True
            await service.reconcile("raid", port)
            assert (await storage.get("event-voice.v1:raid"))["voice"] is None
            port.ensure_voice.reset_mock()
            await service.reconcile("raid", port)
            port.ensure_voice.assert_not_awaited()
            port.ensure_voice.return_value = {"channelId": "301", "resourceKey": "voice:raid"}
            joined = await skill.handle(context(storage, port, actor=11), "event-voice-join", payload)
            assert joined["channelId"] == "301"
            assert (await service.get("raid"))["chat"] == chat
            assert not await service.occurrences("raid")
    run(scenario)


def test_concurrent_join_reuses_effect_lock_and_pending_receipt_recovers():
    async def scenario():
        storage = Storage()
        service, event, port = await fixture(storage, lambda: NOW)
        payload = {"eventId": "raid", "eventRevision": event["revision"]}
        entered, release = asyncio.Event(), asyncio.Event()
        async def ensure(**kwargs):
            entered.set()
            await release.wait()
            raise TimeoutError("simulated lost response")
        port.ensure_voice.side_effect = ensure
        with patch("gamerhq_skill_event_manager.service.time.time", return_value=NOW):
            skill = create_skill()
            first = asyncio.create_task(skill.handle(context(storage, port), "event-voice-join", payload))
            await entered.wait()
            try:
                with pytest.raises(ManagementConflictError):
                    await skill.handle(context(storage, port, actor=11), "event-voice-join", payload)
            finally:
                release.set()
                with pytest.raises(TimeoutError):
                    await first
            assert (await storage.get("event-voice.v1:raid"))["pending"] is True
            with pytest.raises(ManagementConflictError):
                await skill.handle(context(storage, port), "event-voice-join", payload)
            port.ensure_voice.side_effect = None
            port.retire_voice.return_value = False
            await service.reconcile("raid", port)
            assert (await storage.get("event-voice.v1:raid"))["pending"] is False
            assert await storage.get("effect.v1:raid") is None
    run(scenario)


def test_legacy_voice_blocks_second_room_and_disabled_or_paused_denied():
    async def scenario():
        storage = Storage()
        service, event, port = await fixture(storage, lambda: NOW)
        payload = {"eventId": "raid", "eventRevision": event["revision"]}
        row = {"id": "raid:1", "eventId": "raid", "startAt": 1, "status": "completed",
               "participants": ["10"], "voice": {"channelId": "999", "resourceKey": "voice:raid:1"}}
        await storage.compare_and_set("occurrence.v2:raid:1", None, row)
        with patch("gamerhq_skill_event_manager.service.time.time", return_value=NOW):
            skill = create_skill()
            with pytest.raises(ManagementConflictError):
                await skill.handle(context(storage, port), "event-voice-join", payload)
            await service.set_status("raid", event["revision"], "paused")
            with pytest.raises(PermissionError):
                await skill.handle(context(storage, port), "event-voice-join", {**payload, "eventRevision": 2})
            port.ensure_voice.assert_not_awaited()
    run(scenario)


def test_leave_revokes_voice_and_disabled_event_does_not_open_room():
    async def scenario():
        storage = Storage()
        service, event, port = await fixture(storage, lambda: NOW)
        skill = create_skill()
        payload = {"eventId": "raid", "eventRevision": event["revision"]}
        with patch("gamerhq_skill_event_manager.service.time.time", return_value=NOW):
            await skill.handle(context(storage, port, actor=11), "event-voice-join", payload)
            await service.attendance_action("raid", "11", "leave-series", revision=event["revision"])
            current = await service.get("raid")
            assert "11" not in current["members"]
            port.retire_voice.return_value = False
            await service.reconcile("raid", port)
            assert port.ensure_voice.await_args.kwargs["member_ids"] == (10,)
            payload["eventRevision"] = current["revision"]
            with pytest.raises(PermissionError):
                await skill.handle(context(storage, port, actor=11), "event-voice-join", payload)
            current = await service.get("raid")
            await service.update({**current["config"], "voiceEnabled": False,
                "eventId": "raid", "revision": current["revision"],
                "members": current["members"], "invited": current["invited"]})
            payload["eventRevision"] = (await service.get("raid"))["revision"]
            port.ensure_voice.reset_mock()
            with pytest.raises(PermissionError):
                await skill.handle(context(storage, port), "event-voice-join", payload)
            port.ensure_voice.assert_not_awaited()
            await service.reconcile("raid", port)
            assert port.ensure_voice.await_args.kwargs["member_ids"] == ()
    run(scenario)

def test_trusted_departure_retires_only_exact_saved_room_without_domain_changes():
    async def scenario():
        storage = Storage()
        service, event, port = await fixture(storage, lambda: NOW)
        skill = create_skill()
        payload = {"eventId": "raid", "eventRevision": event["revision"]}
        with patch("gamerhq_skill_event_manager.service.time.time", return_value=NOW):
            await skill.handle(context(storage, port), "event-voice-join", payload)
            before = await service.get("raid")
            retire = {"eventId": "raid", "channelId": "300"}
            for actor in (10, 11, 40, True):
                with pytest.raises(PermissionError):
                    await skill.handle(context(storage, port, actor=actor), "event-voice-retire", retire)
            with pytest.raises(PermissionError):
                await skill.handle(context(storage, port, actor=None, guild=0), "event-voice-retire", retire)
            with pytest.raises(ValueError):
                await skill.handle(context(storage, port, actor=None), "event-voice-retire", {**retire, "channelId": "bad"})
            assert await skill.handle(context(storage, port, actor=None), "event-voice-retire",
                {**retire, "channelId": "301"}) == {"retired": False}
            port.retire_voice.assert_not_awaited()
            port.retire_voice.return_value = False
            assert await skill.handle(context(storage, port, actor=None), "event-voice-retire", retire) == {"retired": False}
            assert (await storage.get("event-voice.v1:raid"))["voice"]["channelId"] == "300"
            port.retire_voice.return_value = True
            assert await skill.handle(context(storage, port, actor=None), "event-voice-retire", retire) == {"retired": True}
            assert (await storage.get("event-voice.v1:raid")) == {"voice": None, "pending": False}
            assert await storage.get("effect.v1:raid") is None
            assert await service.get("raid") == before
            assert not await service.occurrences("raid")
            port.retire_voice.reset_mock()
            assert await skill.handle(context(storage, port, actor=None), "event-voice-retire", retire) == {"retired": False}
            port.retire_voice.assert_not_awaited()
            port.ensure_voice.return_value = {"channelId": "301", "resourceKey": "voice:raid"}
            joined = await skill.handle(context(storage, port, actor=11), "event-voice-join", payload)
            assert joined["channelId"] == "301"
            assert await skill.handle(context(storage, port, actor=None), "event-voice-retire", retire) == {"retired": False}
            port.retire_voice.assert_not_awaited()
    run(scenario)


def test_departure_conflicts_with_join_and_preserves_uncertain_retirement():
    async def scenario():
        storage = Storage()
        service, event, port = await fixture(storage, lambda: NOW)
        skill = create_skill()
        payload = {"eventId": "raid", "eventRevision": event["revision"]}
        retire = {"eventId": "raid", "channelId": "300"}
        with patch("gamerhq_skill_event_manager.service.time.time", return_value=NOW):
            await skill.handle(context(storage, port), "event-voice-join", payload)
            entered, release = asyncio.Event(), asyncio.Event()

            async def fail_retirement(**kwargs):
                entered.set()
                await release.wait()
                raise TimeoutError("simulated lost retirement response")

            port.retire_voice.side_effect = fail_retirement
            task = asyncio.create_task(skill.handle(context(storage, port, actor=None), "event-voice-retire", retire))
            await entered.wait()
            try:
                with pytest.raises(ManagementConflictError):
                    await skill.handle(context(storage, port, actor=11), "event-voice-join", payload)
            finally:
                release.set()
                with pytest.raises(TimeoutError):
                    await task
            assert (await storage.get("event-voice.v1:raid"))["voice"]["channelId"] == "300"
            assert await storage.get("effect.v1:raid") is None
    run(scenario)
