"""Offline named invite ACL regression tests."""
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from gamerhq_skill_event_manager import create_skill
from gamerhq_skill_event_manager.service import EventService
from gamerhq_skill_event_manager.direct_invites import chat_grants
from test_domain import config, timestamp
from test_service import Storage, run

NOW = timestamp("2030-01-06T00:00")


def context(storage, actor=10):
    return SimpleNamespace(storage=storage, actor_id=actor, guild_id=1)


def resources(event_id):
    return SimpleNamespace(ensure_area=AsyncMock(return_value={
        "channelId": "100", "messageId": "200", "resourceKey": "event:" + event_id}),
        ensure_voice=AsyncMock(return_value={"channelId": "300"}))


async def create(storage, **changes):
    with patch("gamerhq_skill_event_manager.service.time.time", return_value=NOW):
        return (await create_skill().handle(context(storage), "create",
            {**config(visibility="private", chatEnabled=True).to_dict(), "requestId": "raid",
             "members": ["20"], "invitationTtlHours": 1, **changes}))["event"]


def test_new_invite_is_chat_only_and_decline_revokes_access():
    async def scenario():
        storage = Storage()
        state = await create(storage)
        service = EventService(storage, clock=lambda: NOW)
        port = resources(state["id"])
        assert state["members"] == ["10"] and state["invited"] == ["20"]
        assert chat_grants(state, NOW) == {"20": 1}
        await service.reconcile(state["id"], port)
        assert port.ensure_area.await_args.kwargs["member_ids"] == (10, 20)
        assert all(row["participants"] == ["10"] and row["attendance"] == []
                   for row in await service.occurrences(state["id"]))
        port.ensure_voice.assert_not_awaited()
        with pytest.raises(PermissionError):
            await service.attendance_action(state["id"], "20", "join")
        result = await service.respond_to_invitation(state["id"], "20", revision=1, accept=False)
        assert result == {"state": "declined", "synchronizationPending": True}
        await service.reconcile(state["id"], port)
        assert port.ensure_area.await_args.kwargs["member_ids"] == (10,)
        assert chat_grants(await service.get(state["id"]), NOW) == {}
    run(scenario)


def test_old_invites_do_not_gain_new_rights_on_upgrade_or_unrelated_edit():
    async def scenario():
        storage = Storage()
        service = EventService(storage, clock=lambda: NOW)
        state = await service.create({**config(visibility="private").to_dict(),
                                      "ownerId": "10", "invited": ["20"], "requestId": "raid"})
        port = resources(state["id"])
        with patch("gamerhq_skill_event_manager.service.time.time", return_value=NOW):
            edited = (await create_skill().handle(context(storage), "update",
                {**state["config"], "eventId": "raid", "revision": 1, "invited": ["20", "30"]}))["event"]
        assert chat_grants(edited, NOW) == {"30": 2}
        await service.reconcile("raid", port)
        assert port.ensure_area.await_args.kwargs["member_ids"] == (10, 30)
    run(scenario)


def test_application_invite_does_not_bypass_approval():
    async def scenario():
        storage = Storage()
        await create(storage, kind="once", weekdays=[], startDate="2030-01-07",
                     participationMode="application_required", applicationQuestions=[])
        service = EventService(storage, clock=lambda: NOW)
        port = resources("raid")
        await service.reconcile("raid", port)
        assert port.ensure_area.await_args.kwargs["member_ids"] == (10, 20)
        with pytest.raises(ValueError, match="requires an application"):
            await service.respond_to_invitation("raid", "20", revision=1, accept=True)
        assert (await service.get("raid"))["members"] == ["10"]
    run(scenario)
