from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from gamerhq_skill_event_manager.service import EventService
from gamerhq_skill_event_manager.skill import EventManagerSkill
from skill_runtime import ManagementConflictError
from test_domain import config, timestamp
from test_service import Storage, run


def test_plan_windows_and_atomic_roster_capacity_with_restart():
    async def scenario():
        storage = Storage()
        clock = lambda: timestamp("2030-01-03T10:00")
        service = EventService(storage, clock=clock)
        event = await service.create({**config(startDate="2030-01-03", maxPlayers=2).to_dict(),
                                      "ownerId": "10", "members": ["20"], "invited": ["30"]})
        eid = event["id"]
        short = await service.attendance_plan(eid, "20")
        long = await service.attendance_plan(eid, "20", days=28)
        assert 2 < len(short["sessions"]) < len(long["sessions"]) <= 29
        assert long["sessions"][:len(short["sessions"])] == short["sessions"]
        assert all(row["startAt"] <= clock() + 14 * 86400 for row in short["sessions"])
        with pytest.raises(PermissionError):
            await service.attendance_plan(eid, "30")
        with pytest.raises(ValueError):
            await service.attendance_plan(eid, "20", days=90)
        first, second, third = short["sessions"][:3]
        def change(row, attending):
            return {"startAt": row["startAt"], "revision": row["revision"], "attending": attending}
        assert (await service.save_attendance(eid, "20", revision=1, changes=[change(first, False), change(second, False)]))["updated"] == 2
        restarted = EventService(storage, clock=clock)
        current = (await restarted.attendance_plan(eid, "20"))["sessions"]
        assert [row["attending"] for row in current[:3]] == [False, False, True]
        filled = await restarted.participate(eid, current[0]["startAt"], ["10", "40"], revision=current[0]["revision"])
        with pytest.raises(ValueError, match="full"):
            await restarted.save_attendance(eid, "20", revision=1, changes=[change(third, False), change(filled, True)])
        assert (await restarted.attendance_plan(eid, "20"))["sessions"][2]["attending"]
        with pytest.raises(ManagementConflictError):
            await restarted.save_attendance(eid, "20", revision=1, changes=[change(first, True)])
    run(scenario)


def test_consent_idempotence_and_private_access_reconciliation():
    async def scenario():
        storage = Storage()
        service = EventService(storage, clock=lambda: timestamp("2030-01-03T10:00"))
        event = await service.create({**config(startDate="2030-01-03").to_dict(),
                                      "ownerId": "10", "members": ["20"], "invited": ["20", "30", "40"]})
        eid = event["id"]
        assert event["invited"] == ["30", "40"]
        resources = SimpleNamespace(ensure_area=AsyncMock(return_value={"channelId": "100", "messageId": "200"}))
        await service.reconcile(eid, resources)
        assert resources.ensure_area.await_args.kwargs["member_ids"] == (10, 20)
        assert (await service.pending_invitations("30"))[0]["eventId"] == eid
        assert await service.pending_invitations("20") == []
        assert (await service.respond_to_invitation(eid, "99", revision=1, accept=True))["state"] == "resolved"
        assert (await service.respond_to_invitation(eid, "30", revision=1, accept=True))["state"] == "accepted"
        assert (await service.respond_to_invitation(eid, "30", revision=1, accept=True))["state"] == "resolved"
        with pytest.raises(ManagementConflictError):
            await service.respond_to_invitation(eid, "40", revision=1, accept=False)
        assert (await service.respond_to_invitation(eid, "40", revision=2, accept=False))["state"] == "declined"
        await service.reconcile(eid, resources)
        assert resources.ensure_area.await_args.kwargs["member_ids"] == (10, 20, 30)
        assert all(row["participants"] == ["10", "20", "30"] for row in await service.occurrences(eid))
        await service.attendance_action(eid, "30", "leave-series", revision=3)
        await service.reconcile(eid, resources)
        assert resources.ensure_area.await_args.kwargs["member_ids"] == (10, 20)
        assert (await service.get(eid))["invited"] == []
    run(scenario)


def test_actor_bound_creation_does_not_force_membership():
    async def scenario():
        ctx = SimpleNamespace(storage=Storage(), actor_id=10)
        skill = EventManagerSkill()
        result = await skill.handle(ctx, "create", {**config().to_dict(), "requestId": "consent-raid", "members": "20,30"})
        event = result["event"]
        assert event["members"] == ["10"] and event["invited"] == ["20", "30"]
        ctx.actor_id = 20
        assert (await skill.handle(ctx, "my-events", {}))["events"] == []
        assert len((await skill.handle(ctx, "invitations", {}))["invitations"]) == 1
    run(scenario)


def test_invitation_capacity_and_revocation_are_revision_checked():
    async def scenario():
        service = EventService(Storage(), clock=lambda: timestamp("2030-01-03T10:00"))
        event = await service.create({**config(maxPlayers=2).to_dict(), "ownerId": "10", "invited": ["20", "30"]})
        eid = event["id"]
        await service.materialize(eid)
        assert (await service.respond_to_invitation(eid, "20", revision=1, accept=True))["state"] == "accepted"
        with pytest.raises(ManagementConflictError):
            await service.respond_to_invitation(eid, "30", revision=1, accept=True)
        with pytest.raises(ValueError, match="membership"):
            await service.respond_to_invitation(eid, "30", revision=2, accept=True)
        assert (await service.get(eid))["invited"] == ["30"]
        await service.update({**event["config"], "eventId": eid, "revision": 2, "invited": []})
        assert (await service.respond_to_invitation(eid, "30", revision=2, accept=True))["state"] == "resolved"
        assert (await service.get(eid))["members"] == ["10", "20"]
    run(scenario)
