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


def test_finished_once_is_retired_at_72_hours_but_recurring_series_survives():
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from gamerhq_skill_event_manager import create_skill
    from gamerhq_skill_event_manager.service import COMPLETED_EVENT_RETENTION_SECONDS

    async def scenario():
        storage = Storage()
        now = [timestamp("2030-01-06T00:00")]
        service = EventService(storage, clock=lambda: now[0])
        skill = create_skill()
        event = await service.create({**once(), "ownerId": "100"})
        recurring = await service.create({**config().to_dict(), "ownerId": "200"})
        event_id = event["id"]
        resources = SimpleNamespace(
            ensure_area=AsyncMock(return_value={"channelId": "10", "messageId": "20"}),
            retire_area=AsyncMock(return_value=True),
        )
        await service.reconcile(event_id, resources)
        row = (await service.occurrences(event_id))[0]
        now[0] = row["startAt"]
        await skill.tick_event(service, await service.get(event_id), resources)
        now[0] = row["startAt"] + event["config"]["durationMinutes"] * 60
        await skill.tick_event(service, await service.get(event_id), resources)
        assert (await service.occurrences(event_id))[0]["status"] == "completed"
        now[0] += COMPLETED_EVENT_RETENTION_SECONDS - 1
        await skill.tick_event(service, await service.get(event_id), resources)
        assert (await service.get(event_id))["status"] == "active"
        resources.retire_area.assert_not_awaited()
        now[0] += 1
        await skill.tick_event(service, await service.get(event_id), resources)
        ended = await service.get(event_id)
        assert ended["status"] == "deleted" and ended["deletionReason"] == "retention_expired"
        assert ended["areaRetired"]
        assert (await service.history(event_id))["occurrences"][0]["status"] == "completed"
        await skill.tick_event(service, ended, resources)
        resources.retire_area.assert_awaited_once_with(key=event["resourceKey"])
        assert (await service.expire_finished_once(recurring["id"]))["status"] == "active"
    run(scenario)


def test_future_unmaterialized_event_can_be_left_and_stale_card_is_rejected():
    import pytest
    from skill_runtime import ManagementConflictError

    async def scenario():
        service = service_for(Storage())
        event = await service.create({**once(startDate="2030-06-07"), "ownerId": "100"})
        event_id = event["id"]
        assert await service.materialize(event_id) == []
        with pytest.raises(ManagementConflictError):
            await service.attendance_action(event_id, "100", "leave", start_at=1)
        assert (await service.get(event_id))["ownerId"] == "100"
        await service.attendance_action(event_id, "100", "leave")
        assert (await service.get(event_id))["status"] == "deleted"
    run(scenario)


def test_explicit_delete_retires_native_area_and_preserves_history_on_retry():
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    import pytest

    async def scenario(visibility, recurring):
        storage = Storage()
        service = service_for(storage)
        settings = config(visibility=visibility, chatEnabled=True, voiceEnabled=False).to_dict() if recurring else once(visibility=visibility, chatEnabled=True, voiceEnabled=False)
        event = await service.create({**settings, "ownerId": "100", "invited": ["200"]})
        event_id = event["id"]
        resources = SimpleNamespace(
            ensure_area=AsyncMock(return_value={"channelId": "10", "messageId": "20"}),
            retire_area=AsyncMock(side_effect=[TimeoutError("Uncertain remote result"), True]),
        )
        await service.reconcile(event_id, resources)
        before = await service.get(event_id)
        occurrences = await service.occurrences(event_id)
        assert occurrences
        await service.set_status(event_id, before["revision"], "deleted", retire_native=True)
        deleted = await service.get(event_id)
        assert deleted["deletionReason"] == "manual_delete"
        assert not deleted["invited"] and not deleted["invitationExpiresAt"]
        assert await service.list() == []
        assert {row["id"] for row in await service.occurrences(event_id)} == {row["id"] for row in occurrences}
        assert all(row["status"] == "cancelled" for row in await service.occurrences(event_id))
        with pytest.raises(TimeoutError):
            await service.reconcile(event_id, resources)
        assert not (await service.get(event_id)).get("areaRetired")
        service = service_for(storage)
        ended = await service.reconcile(event_id, resources)
        assert ended["areaRetired"] and ended["chat"] is None
        await service.reconcile(event_id, resources)
        assert resources.retire_area.await_count == 2
        resources.ensure_area.assert_awaited_once()

    for visibility in ("public", "private"):
        for recurring in (False, True):
            run(lambda: scenario(visibility, recurring))


def test_explicit_delete_keeps_imported_area_for_separate_review():
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    async def scenario():
        storage = Storage()
        service = service_for(storage)
        event = await service.create({**once(chatEnabled=True, voiceEnabled=False), "ownerId": "100"})
        event_id = event["id"]
        resources = SimpleNamespace(
            ensure_area=AsyncMock(return_value={"channelId": "10", "messageId": "20"}),
            retire_area=AsyncMock(return_value=True),
        )
        await service.reconcile(event_id, resources)
        before = await service.get(event_id)
        assert await storage.transact(checks={service.key(event_id): before},
                                      writes={service.key(event_id): {**before, "legacyEventIds": [123]}})
        await service.set_status(event_id, before["revision"], "deleted", retire_native=True)
        ended = await service.reconcile(event_id, resources)
        assert ended["deletionReason"] == "manual_delete_legacy"
        assert ended["chat"] and not ended.get("areaRetired")
        resources.retire_area.assert_not_awaited()
    run(scenario)


def test_retained_native_cleanup_is_explicit_revision_checked_and_excludes_imports():
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    import pytest
    from skill_runtime import ManagementConflictError
    from gamerhq_skill_event_manager import create_skill

    async def scenario():
        storage = Storage()
        service = service_for(storage)
        active = await service.create({**once(), "ownerId": "100"})
        ids = []
        for imported in (False, True):
            event = await service.create({**once(chatEnabled=True), "ownerId": "100"})
            before = await service.get(event["id"])
            old = {**before, "status": "deleted", "chat": {"channelId": "10"}}
            if imported:
                old["legacyEventIds"] = [123]
            assert await storage.transact(checks={service.key(event["id"]): before},
                                          writes={service.key(event["id"]): old})
            ids.append(event["id"])
        skill = create_skill()
        ctx = SimpleNamespace(storage=storage, actor_id=100)
        listed = await skill.handle(ctx, "cleanup-list", {})
        assert [event["id"] for event in listed["events"]] == [ids[0]]
        for ident in (active["id"], ids[1]):
            with pytest.raises(ValueError, match="not eligible"):
                await service.request_retained_area_cleanup(ident, 1)
        preview = await skill.handle(ctx, "cleanup-preview", {"eventId": ids[0]})
        with pytest.raises(ManagementConflictError):
            await service.request_retained_area_cleanup(ids[0], preview["revision"] + 1)
        assert (await service.get(ids[0])).get("deletionReason") is None
        await skill.handle(ctx, "cleanup", {"eventId": ids[0], "revision": preview["revision"]})
        assert (await service.get(ids[0]))["deletionReason"] == "manual_delete"
        assert (await skill.handle(ctx, "cleanup-list", {}))["events"] == []
        resources = SimpleNamespace(retire_area=AsyncMock(return_value=True), ensure_area=AsyncMock())
        await service.reconcile(ids[0], resources)
        assert (await service.get(ids[0]))["areaRetired"]
        resources.retire_area.assert_awaited_once()
        resources.ensure_area.assert_not_awaited()
        assert (await service.get(ids[1]))["chat"]
    run(scenario)


def test_old_delete_contract_does_not_retire_chat_but_reviewed_contract_does():
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from gamerhq_skill_event_manager import create_skill

    async def scenario():
        storage = Storage()
        service = service_for(storage)
        skill = create_skill()
        ctx = SimpleNamespace(storage=storage, actor_id=100)
        for op in ("delete", "delete-retire"):
            event = await service.create({**once(chatEnabled=True), "ownerId": "100"})
            event_id = event["id"]
            resources = SimpleNamespace(ensure_area=AsyncMock(return_value={"channelId": "10"}),
                                        retire_area=AsyncMock(return_value=True))
            await service.reconcile(event_id, resources)
            before = await service.get(event_id)
            if op == "delete":
                await skill.handle(ctx, op, {"eventId": event_id, "revision": before["revision"]})
                ended = await service.reconcile(event_id, resources)
                assert ended["chat"] and not ended.get("areaRetired")
                resources.retire_area.assert_not_awaited()
            else:
                preview = await skill.handle(ctx, "delete-retire-preview", {"eventId": event_id})
                assert "messages will be deleted" in preview["retention"]
                await skill.handle(ctx, op, {"eventId": event_id, "revision": preview["revision"]})
                ended = await service.reconcile(event_id, resources)
                assert ended["areaRetired"] and ended["chat"] is None
                resources.retire_area.assert_awaited_once()
    run(scenario)
