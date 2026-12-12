"""Exercise the actual SDK management router and registered Skill handlers.

Synthetic storage/authority/resources only; no Discord, live data or scheduler.
The production Skill continues to depend only on public contracts.
"""
from types import MappingProxyType, SimpleNamespace
from unittest.mock import patch

import pytest

from skill_runtime.runtime.management_router import (
    SkillManagementError, SkillManagementConflictError, SkillManagementRouter,
)
from skill_runtime.runtime.registration import ScopedSkillManagementRegistration
from skill_runtime.runtime.registry import SkillRegistry

from gamerhq_skill_event_manager import create_skill
from gamerhq_skill_event_manager.service import EventService
import test_lobby_moderation as lobby
import test_direct_invites as invite
import test_voice_lifecycle as voice
import test_reminder_delivery as reminder
from test_service import Storage, run


async def registered(ctx):
    """Use the exact registration/immutable Mapping boundary, not skill.handle."""
    skill = create_skill()
    registry = SkillRegistry()
    registry.register(skill)
    router = SkillManagementRouter(registry)

    async def context_factory(guild_id, skill_id):
        assert guild_id == ctx.guild_id and skill_id == "event-manager"
        return ctx

    await skill.register(SimpleNamespace(
        management=ScopedSkillManagementRegistration(
            router, skill_id="event-manager", context_factory=context_factory),
        scheduler=SimpleNamespace(register_handler=lambda *_: None),
    ))

    async def call(operation, payload):
        return await router.call(guild_id=ctx.guild_id, skill_id="event-manager",
                                 contract_id=f"event-manager.{operation}.v1", payload=payload)

    return call


def test_registered_lobby_preview_confirm_and_rejection():
    async def scenario():
        storage = Storage()
        service = EventService(storage, clock=lambda: lobby.NOW)
        state = await lobby.event(service, "public")
        await lobby.event(service, "private", visibility="private")
        await lobby.event(service, "official", official=True)
        ctx = lobby.context(storage)
        call = await registered(ctx)
        with patch("gamerhq_skill_event_manager.service.time.time", return_value=lobby.NOW):
            rows = (await call("lobby-list", {}))["lobbies"]
            assert len(rows) == 1 and rows[0]["eventId"] == state["id"]
            payload = lobby.request(rows[0])
            with pytest.raises(SkillManagementError):
                await call("lobby-close-preview", {**payload, "actorId": 20})
            with pytest.raises(SkillManagementConflictError):
                await call("lobby-close-preview", {**payload, "eventRevision": 999})
            before = await service.occurrences(state["id"])
            proof = await call("lobby-close-preview", payload)
            assert isinstance(proof, MappingProxyType)
            assert proof["actorId"] == "20"
            assert await service.occurrences(state["id"]) == before
            ctx.actor_id = 21
            with pytest.raises(SkillManagementError):
                await call("lobby-close-confirm", {"preview": proof, "confirmed": True})
            ctx.actor_id = 20
            ctx.management_authority.allows.return_value = False
            with pytest.raises(SkillManagementError):
                await call("lobby-close-confirm", {"preview": proof, "confirmed": True})
            ctx.management_authority.allows.return_value = True
            assert await service.occurrences(state["id"]) == before
            result = await call("lobby-close-confirm", {"preview": proof, "confirmed": True})
            assert result["state"] == "cancelled"
            assert (await service.occurrences(state["id"]))[0]["status"] == "cancelled"
            assert (await service.occurrences(state["id"]))[1:] == before[1:]
            with pytest.raises(SkillManagementError):
                await call("lobby-close-confirm", {"preview": proof, "confirmed": True})
            assert len([key for key in storage.data if key.startswith("moderation.v1:")]) == 1
    run(scenario)


def test_registered_invitation_claim_result_and_no_repeat():
    async def scenario():
        storage = Storage()
        await invite.create(storage)
        service = EventService(storage, clock=lambda: invite.NOW)
        await service.reconcile("raid", invite.resources("raid"))
        ctx = invite.context(storage)
        call = await registered(ctx)
        payload = {"eventId": "raid", "memberId": "20", "generation": 1}
        with patch("gamerhq_skill_event_manager.service.time.time", return_value=invite.NOW):
            ctx.actor_id = 30
            with pytest.raises(SkillManagementError):
                await call("invite-notification-claim", payload)
            ctx.actor_id = 10
            with pytest.raises(SkillManagementError):
                await call("invite-notification-claim", {**payload, "generation": True})
            claim = await call("invite-notification-claim", payload)
            assert claim["sendAuthorized"] and claim["channelId"] == "100"
            assert not (await call("invite-notification-claim", payload))["sendAuthorized"]
            result = {**payload, "attemptId": claim["attemptId"], "delivered": True}
            assert await call("invite-notification-result", result) == {"notificationState": "delivered"}
            assert await call("invite-notification-result", result) == {"notificationState": "delivered"}
            with pytest.raises(SkillManagementConflictError):
                await call("invite-notification-result", {**result, "delivered": False})
    run(scenario)


def test_registered_voice_join_validates_actor_and_revision():
    async def scenario():
        storage = Storage()
        service, _, row, payload, port = await voice.fixture(storage, lambda: voice.NOW)
        ctx = voice.context(storage, port, actor=20)
        call = await registered(ctx)
        with patch("gamerhq_skill_event_manager.service.time.time", return_value=voice.NOW):
            with pytest.raises(SkillManagementError):
                await call("voice-join", payload)
            ctx.actor_id = 11
            with pytest.raises(SkillManagementError):
                await call("voice-join", {**payload, "actorId": 11})
            with pytest.raises(SkillManagementConflictError):
                await call("voice-join", {**payload, "eventRevision": 999})
            port.ensure_voice.assert_not_awaited()
            joined = await call("voice-join", payload)
            assert joined["channelId"] == "300" and joined["resourceKey"] == "voice:" + row["id"]
            assert port.ensure_voice.await_args.kwargs["member_ids"] == (10, 11)
            assert (await service.occurrences("raid"))[0]["attendance"] == []
    run(scenario)


def test_registered_reminder_claim_reserves_each_target_once():
    async def scenario():
        storage = Storage()
        now = reminder.START - 600
        await reminder.fixture(storage, lambda: now)
        ctx = reminder.context(storage)
        call = await registered(ctx)
        with patch("gamerhq_skill_event_manager.service.time.time", return_value=now):
            item = (await call("reminders-due", {}))["reminders"][0]
            assert item["targets"] == ["chat", "10", "11"]
            payload = reminder.request(item, "chat")
            ctx.actor_id = 10
            with pytest.raises(SkillManagementError):
                await call("reminder-claim", payload)
            ctx.actor_id = None
            assert not (await call("reminder-claim", reminder.request(item, "20")))["sendAuthorized"]
            assert not (await call("reminder-claim", {**payload, "eventRevision": 999}))["sendAuthorized"]
            for target in item["targets"]:
                payload = reminder.request(item, target)
                assert (await call("reminder-claim", payload))["sendAuthorized"]
                assert not (await call("reminder-claim", payload))["sendAuthorized"]
            assert await call("reminders-due", {}) == {"reminders": []}
            assert len([key for key in storage.data if key.startswith("reminder.v2:")]) == 3
    run(scenario)
