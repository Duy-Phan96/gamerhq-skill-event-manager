"""Regression coverage for issue #15; real Discord cleanup is Host-owned."""
from gamerhq_skill_event_manager.service import EventService
from test_domain import config, timestamp
from test_service import Storage, run


def once(**changes):
    return config(**{"kind": "once", "weekdays": [], "startDate": "2030-01-07",
                     "visibility": "public", **changes}).to_dict()


def service_for(storage):
    return EventService(storage, clock=lambda: timestamp("2030-01-06T00:00"))


def test_host_departure_uses_join_order_and_ends_empty_event():
    async def scenario():
        storage = Storage()
        service = service_for(storage)
        event = await service.create({**once(), "ownerId": "100", "invited": ["900"]},
                                     event_id="test-transfer")
        event_id = event["id"]
        await service.materialize(event_id)
        await service.attendance_action(event_id, "300", "join")
        await service.attendance_action(event_id, "200", "join")
        service = service_for(storage)
        await service.attendance_action(event_id, "100", "leave")
        changed = await service.get(event_id)
        assert changed["ownerId"] == "300"
        assert changed["enrollmentOrder"] == ["300", "200"]
        assert "100" not in changed["members"]
        assert "100" in changed["revokedAccess"]
        assert (await service.occurrences(event_id))[0]["participants"] == ["200", "300"]
        # The original request remains idempotent even after host transfer.
        retry = await service.create({**once(), "ownerId": "100", "invited": ["900"]},
                                     event_id=event_id)
        assert retry["ownerId"] == "300"
        await service.attendance_action(event_id, "300", "leave")
        assert (await service.get(event_id))["ownerId"] == "200"
        await service.attendance_action(event_id, "200", "leave")
        ended = await service.get(event_id)
        assert ended["status"] == "deleted"
        assert ended["deletionReason"] == "empty_event"
        assert not ended.get("ownerId") and ended["members"] == [] and ended["invited"] == []
        assert await service.list() == []
        assert all(row["status"] == "cancelled" for row in await service.occurrences(event_id))
        assert await service_for(storage).materialize(event_id) == []
    run(scenario)


def test_confirmed_creation_order_and_rejoin_order():
    async def scenario():
        service = service_for(Storage())
        event = await service.create({**once(), "ownerId": "100", "members": ["400", "200"]})
        event_id = event["id"]
        await service.materialize(event_id)
        await service.attendance_action(event_id, "400", "leave")
        await service.attendance_action(event_id, "400", "join")
        await service.attendance_action(event_id, "100", "leave")
        changed = await service.get(event_id)
        assert changed["ownerId"] == "200"
        assert changed["enrollmentOrder"] == ["200", "400"]
        assert "400" not in changed["revokedAccess"]
    run(scenario)


def test_invitation_acceptance_order_and_recurring_session_skip():
    async def scenario():
        service = service_for(Storage())
        event = await service.create({**config(visibility="public").to_dict(),
                                      "ownerId": "100", "invited": ["200", "300", "900"]})
        event_id = event["id"]
        await service.materialize(event_id)
        for actor in ("300", "200"):
            current = await service.get(event_id)
            await service.respond_to_invitation(event_id, actor, revision=current["revision"], accept=True)
        await service.attendance_action(event_id, "100", "leave")
        assert (await service.get(event_id))["ownerId"] == "100"
        current = await service.get(event_id)
        await service.attendance_action(event_id, "100", "leave-series", revision=current["revision"])
        changed = await service.get(event_id)
        assert changed["ownerId"] == "300"
        assert changed["enrollmentOrder"] == ["300", "200"]
        assert all("100" not in row["participants"] for row in await service.occurrences(event_id))
        assert "900" not in changed["members"]
    run(scenario)


def test_only_host_leaves_with_pending_invitation():
    async def scenario():
        service = service_for(Storage())
        event = await service.create({**once(), "ownerId": "100", "invited": ["200"]})
        await service.attendance_action(event["id"], "100", "leave")
        ended = await service.get(event["id"])
        assert ended["status"] == "deleted" and not ended["invited"]
    run(scenario)


def test_empty_area_retirement_is_retryable_and_never_recreated():
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    import pytest

    async def scenario():
        service = service_for(Storage())
        event = await service.create({**once(), "ownerId": "100"})
        event_id = event["id"]
        resources = SimpleNamespace(
            ensure_area=AsyncMock(return_value={"channelId": "10", "messageId": "20"}),
            retire_area=AsyncMock(side_effect=[TimeoutError("Uncertain remote result"), True]),
        )
        await service.reconcile(event_id, resources)
        await service.attendance_action(event_id, "100", "leave")
        with pytest.raises(ValueError, match="retirement is unavailable"):
            await service.reconcile(event_id, SimpleNamespace())
        with pytest.raises(TimeoutError):
            await service.reconcile(event_id, resources)
        assert not (await service.get(event_id)).get("areaRetired")
        ended = await service.reconcile(event_id, resources)
        assert ended["areaRetired"] and ended["chat"] is None
        await service.reconcile(event_id, resources)
        assert resources.retire_area.await_count == 2
        resources.ensure_area.assert_awaited_once()
    run(scenario)
