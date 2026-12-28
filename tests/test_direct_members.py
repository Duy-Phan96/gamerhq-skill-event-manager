"""GamerHQ #551: an authorized host adds a selected player directly as a member."""
from unittest.mock import patch

import pytest
from skill_runtime import ManagementConflictError

from gamerhq_skill_event_manager import create_skill
from gamerhq_skill_event_manager.service import EventService
from test_direct_invites import NOW, context, create, resources
from test_service import Storage, run


async def call(storage, op, payload, *, actor=10):
    with patch("gamerhq_skill_event_manager.service.time.time", return_value=NOW):
        return (await create_skill().handle(context(storage, actor=actor), op, payload))


def edit(state, **changes):
    return {**state["config"], "eventId": state["id"], "revision": state["revision"], **changes}


def test_direct_add_makes_members_for_every_planned_session_with_chat_access():
    async def scenario():
        storage = Storage()
        state = await create(storage, members=["20"], directMembers=True)
        assert state["members"] == ["10", "20"] and state["invited"] == []
        assert "directMembers" not in state["config"]
        updated = (await call(storage, "update", edit(state, members=["10", "20", "30"], directMembers=True)))["event"]
        assert updated["members"] == ["10", "20", "30"] and updated["invited"] == []
        service = EventService(storage, clock=lambda: NOW)
        rows = [r for r in await service.occurrences("raid") if r["status"] == "scheduled"]
        assert rows and all(r["participants"] == ["10", "20", "30"] for r in rows)
        port = resources("raid")
        await service.reconcile("raid", port)
        assert port.ensure_area.await_args.kwargs["member_ids"] == (10, 20, 30)
    run(scenario)


def test_direct_add_turns_a_pending_invitation_into_membership():
    async def scenario():
        storage = Storage()
        state = await create(storage)
        assert state["invited"] == ["20"]
        updated = (await call(storage, "update", edit(state, members=["10", "20"], directMembers=True)))["event"]
        assert updated["members"] == ["10", "20"] and updated["invited"] == []
        assert updated["directInviteGenerations"] == {}
    run(scenario)


def test_without_the_flag_or_authority_new_entries_stay_invitations():
    async def scenario():
        storage = Storage()
        state = await create(storage)
        # Actorless trusted calls cannot prove a deciding host.
        updated = (await call(storage, "update", edit(state, members=["10", "30"], directMembers=True), actor=None))["event"]
        assert updated["members"] == ["10"] and updated["invited"] == ["20", "30"]
        # Another member of the server neither owns nor administers this event.
        updated = (await call(storage, "update", edit(updated, members=["10", "40"], directMembers=True), actor=50))["event"]
        assert updated["members"] == ["10"]
        updated = (await call(storage, "update", edit(updated, members=["10", "60"])))["event"]
        assert updated["members"] == ["10"] and "60" in updated["invited"]
        with pytest.raises(ValueError):
            await call(storage, "update", edit(updated, directMembers="yes"))
    run(scenario)


def test_application_events_still_need_an_application():
    async def scenario():
        storage = Storage()
        state = await create(storage, kind="once", weekdays=[], startDate="2030-01-07", directMembers=True,
                             participationMode="application_required", applicationQuestions=[])
        assert state["members"] == ["10"] and state["invited"] == ["20"]
        updated = (await call(storage, "update", edit(state, members=["10", "30"], directMembers=True)))["event"]
        assert updated["members"] == ["10"] and updated["invited"] == ["20", "30"]
    run(scenario)


def test_capacity_and_stale_revision_are_refused_without_a_change():
    async def scenario():
        storage = Storage()
        state = await create(storage, members=[], maxPlayers=2)
        with pytest.raises(ValueError, match="Maximum players"):
            await call(storage, "validate", edit(state, members=["10", "20", "30"], directMembers=True))
        with pytest.raises(ValueError, match="Maximum players"):
            await call(storage, "update", edit(state, members=["10", "20", "30"], directMembers=True))
        with pytest.raises(ManagementConflictError):
            await call(storage, "update", edit(state, revision=9, members=["10", "20"], directMembers=True))
        assert (await EventService(storage, clock=lambda: NOW).get("raid"))["members"] == ["10"]
    run(scenario)


def test_direct_add_after_leaving_permanently_covers_planned_sessions_again():
    async def scenario():
        storage = Storage()
        state = await create(storage, members=["20"], directMembers=True)
        service = EventService(storage, clock=lambda: NOW)
        await call(storage, "leave-membership", {"eventId": "raid", "revision": state["revision"]}, actor=20)
        left = (await call(storage, "get", {"eventId": "raid"}))["state"]
        assert "20" in left["revokedAccess"]
        back = (await call(storage, "update", edit(left, members=["10", "20"], directMembers=True)))["event"]
        assert back["members"] == ["10", "20"] and "20" not in back["revokedAccess"]
        rows = [r for r in await service.occurrences("raid") if r["status"] == "scheduled"]
        assert rows and all("20" in r["participants"] and "20" not in r.get("optOut", ()) for r in rows)
    run(scenario)
