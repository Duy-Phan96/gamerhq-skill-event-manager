"""On-demand voice contract and existing effect-lock lifecycle regressions."""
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


async def fixture(storage, clock, **changes):
    service = EventService(storage, clock=clock)
    event = await service.create({**config(visibility="private", voiceEnabled=True,
        voiceOpenLeadMinutes=120, **changes).to_dict(), "ownerId": "10", "members": ["11"],
        "invited": ["20"], "requestId": "raid"}, direct_invites=True)
    row = (await service.materialize(event["id"]))[0]
    key = "voice:" + row["id"]
    payload = {"eventId": event["id"], "startAt": row["startAt"],
               "eventRevision": event["revision"], "occurrenceRevision": row["revision"]}
    resources = SimpleNamespace(ensure_area=AsyncMock(return_value={
        "channelId": "100", "messageId": "200", "resourceKey": event["resourceKey"]}),
        ensure_voice=AsyncMock(return_value={"channelId": "300", "resourceKey": key}),
        retire_voice=AsyncMock(return_value=True))
    return service, event, row, payload, resources


def test_voice_join_requires_trusted_accepted_current_participant_and_exact_revisions():
    async def scenario():
        storage = Storage()
        service, event, row, payload, port = await fixture(storage, lambda: NOW)
        skill = create_skill()
        await service.reconcile("raid", port)
        with patch("gamerhq_skill_event_manager.service.time.time", return_value=NOW):
            for actor in (None, True, 20, 40):
                with pytest.raises(PermissionError):
                    await skill.handle(context(storage, port, actor=actor), "voice-join", payload)
            with pytest.raises(PermissionError):
                await skill.handle(context(storage, port, guild=0), "voice-join", payload)
            with pytest.raises(ValueError):
                await skill.handle(context(Storage(), port, guild=2), "voice-join", payload)
            with pytest.raises(ValueError):
                await skill.handle(context(storage, port), "voice-join", {**payload, "actorId": 10})
            with pytest.raises(ManagementConflictError):
                await skill.handle(context(storage, port), "voice-join", {**payload, "eventRevision": 2})
            with pytest.raises(PermissionError):
                await skill.handle(context(storage, port), "voice-join", {**payload, "startAt": row["startAt"] + 1})
            port.ensure_voice.assert_not_awaited()
            before = await service.occurrences("raid")
            joined = await skill.handle(context(storage, port, actor=11), "voice-join", payload)
            assert joined["channelId"] == "300" and joined["resourceKey"] == "voice:" + row["id"]
            assert port.ensure_voice.await_args.kwargs["member_ids"] == (10, 11)
            after = await service.occurrences("raid")
            assert after[1:] == before[1:]
            assert after[0]["participants"] == before[0]["participants"]
            assert after[0]["attendance"] == before[0]["attendance"] == []
            assert after[0]["revision"] == before[0]["revision"]
            assert after[0]["voiceJoinGraceUntil"] == NOW + 120
            assert not (await storage.get("effect.v1:raid"))
    run(scenario)


def test_no_scheduler_precreation_grace_retirement_restart_and_recreate():
    async def scenario():
        storage = Storage()
        now = NOW
        service, event, row, payload, port = await fixture(storage, lambda: now)
        await service.reconcile("raid", port)
        port.ensure_voice.assert_not_awaited()
        now = row["startAt"] - 60
        await service.reconcile("raid", port)
        port.ensure_voice.assert_not_awaited()
        chat = (await service.get("raid"))["chat"]
        skill = create_skill()
        with patch("gamerhq_skill_event_manager.service.time.time", side_effect=lambda: now):
            await skill.handle(context(storage, port), "voice-join", payload)
            now += 60
            service = EventService(storage, clock=lambda: now)
            await service.reconcile("raid", port)
            port.retire_voice.assert_not_awaited()
            now += 61
            port.retire_voice.return_value = False
            await service.reconcile("raid", port)
            assert (await service.occurrences("raid"))[0]["voice"]["channelId"] == "300"
            port.retire_voice.return_value = True
            await service.reconcile("raid", port)
            first = (await service.occurrences("raid"))[0]
            assert first["voice"] is None and "voiceJoinGraceUntil" not in first
            port.ensure_voice.reset_mock()
            await service.reconcile("raid", port)
            port.ensure_voice.assert_not_awaited()
            port.ensure_voice.return_value = {"channelId": "301", "resourceKey": "voice:" + row["id"]}
            result = await skill.handle(context(storage, port, actor=11), "voice-join", payload)
            assert result["channelId"] == "301" and result["resourceKey"] == "voice:" + row["id"]
            assert (await service.get("raid"))["chat"] == chat
            assert (await service.occurrences("raid"))[0]["attendance"] == []
    run(scenario)


def test_simultaneous_join_and_scheduler_share_existing_durable_effect_claim():
    async def scenario():
        storage = Storage()
        service, event, row, payload, port = await fixture(storage, lambda: NOW)
        entered, release = asyncio.Event(), asyncio.Event()
        async def ensure(**kwargs):
            entered.set()
            await release.wait()
            return {"channelId": "300", "resourceKey": kwargs["key"]}
        port.ensure_voice.side_effect = ensure
        with patch("gamerhq_skill_event_manager.service.time.time", return_value=NOW):
            skill = create_skill()
            first = asyncio.create_task(skill.handle(context(storage, port), "voice-join", payload))
            await entered.wait()
            try:
                with pytest.raises(ManagementConflictError):
                    await skill.handle(context(storage, port, actor=11), "voice-join", payload)
                with pytest.raises(ManagementConflictError):
                    await service.reconcile("raid", port)
            finally:
                release.set()
                await first
            retry = await skill.handle(context(storage, port, actor=11), "voice-join", payload)
            assert retry["resourceKey"] == "voice:" + row["id"]
            assert {call.kwargs["key"] for call in port.ensure_voice.await_args_list} == {"voice:" + row["id"]}
            assert await storage.get("effect.v1:raid") is None
    run(scenario)


def test_cancelled_and_paused_sessions_fail_closed_and_wrong_resource_never_returns_link():
    async def scenario():
        storage = Storage()
        service, event, row, payload, port = await fixture(storage, lambda: NOW)
        with patch("gamerhq_skill_event_manager.service.time.time", return_value=NOW):
            skill = create_skill()
            port.ensure_voice.return_value = {"channelId": "300", "resourceKey": "voice:wrong"}
            with pytest.raises(ValueError, match="verify"):
                await skill.handle(context(storage, port), "voice-join", payload)
            assert (await service.occurrences("raid"))[0]["voice"] is None
            assert await storage.get("effect.v1:raid") is None
            port.ensure_voice.reset_mock()
            await service.set_status("raid", event["revision"], "paused")
            with pytest.raises(PermissionError):
                await skill.handle(context(storage, port), "voice-join", payload)
            await service.set_status("raid", event["revision"] + 1, "active")
            await service.transition("raid", row["startAt"], "cancelled", revision=row["revision"])
            with pytest.raises(PermissionError):
                await skill.handle(context(storage, port), "voice-join", payload)
            port.ensure_voice.assert_not_awaited()
    run(scenario)
