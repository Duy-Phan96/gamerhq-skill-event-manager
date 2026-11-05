import asyncio
import copy
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from skill_runtime import ManagementConflictError

from gamerhq_skill_event_manager import create_skill
from gamerhq_skill_event_manager.service import EventService
from test_domain import config, timestamp


class Storage:
    def __init__(self):
        self.data = {}

    async def get(self, key):
        return copy.deepcopy(self.data.get(key))

    async def compare_and_set(self, key, expected, value):
        if self.data.get(key) != expected:
            return False
        self.data[key] = copy.deepcopy(value)
        return True

    async def list_keys(self, *, prefix, after="", limit=100):
        return tuple(sorted(k for k in self.data if k.startswith(prefix) and k > after)[:limit])

    async def transact(self, *, checks, writes):
        if any(self.data.get(key) != value for key, value in checks.items()):
            return False
        for key, value in writes.items():
            if value is None:
                self.data.pop(key, None)
            else:
                self.data[key] = copy.deepcopy(value)
        return True


def run(scenario):
    return asyncio.run(scenario())


def test_edit_preserves_members_resources_and_rejects_stale_write():
    async def scenario():
        storage = Storage()
        service = EventService(storage)
        first = await service.create({**config().to_dict(), "members": ["100", "200"]})
        changed = await service.update({**config(localTime="20:00").to_dict(), "eventId": first["id"], "revision": 1})
        assert changed["members"] == ["100", "200"]
        assert changed["resourceKey"] == first["resourceKey"]
        assert changed["revision"] == 2
        with pytest.raises(ManagementConflictError):
            await service.update({**config().to_dict(), "eventId": first["id"], "revision": 1})
        with pytest.raises(ValueError):
            await service.update({**config(maxPlayers=1).to_dict(), "eventId": first["id"], "revision": 2})
    run(scenario)


def test_restart_materialization_and_claims_are_idempotent():
    async def scenario():
        storage = Storage()
        now = timestamp("2030-01-06T00:00")
        service = EventService(storage, clock=lambda: now)
        event = await service.create({**config(autoEnroll=True).to_dict(), "members": ["100"]})
        first = await service.materialize(event["id"])
        assert len(first) == 12
        service = EventService(storage, clock=lambda: now)
        assert await service.materialize(event["id"]) == []
        assert first[0]["participants"] == ["100"]
        assert all(row["attendance"] == [] and row["voice"] is None for row in first)
        assert await service.claim_reminder(event["id"], first[0]["startAt"], "100")
        assert not await service.claim_reminder(event["id"], first[0]["startAt"], "100")
        assert not await service.claim_reminder(event["id"], first[0]["startAt"], "200")
        assert await service.claim_reminder(event["id"], first[1]["startAt"], "100")
    run(scenario)


def test_occurrence_participation_is_separate_and_cancelled_slots_keep_history():
    async def scenario():
        storage = Storage()
        service = EventService(storage, clock=lambda: timestamp("2030-01-06T00:00"))
        event = await service.create({**config().to_dict(), "members": ["100"]})
        rows = await service.materialize(event["id"])
        assert rows[0]["participants"] == ["100"]
        participated = await service.participate(event["id"], rows[0]["startAt"], ["100"], revision=1)
        assert participated["participants"] == ["100"]
        assert (await service.occurrences(event["id"]))[1]["participants"] == ["100"]
        await service.update({**config(weekdays=[2]).to_dict(), "eventId": event["id"], "revision": 1})
        await service.materialize(event["id"])
        cancelled = (await service.occurrences(event["id"]))[0]
        assert cancelled["status"] == "cancelled" and cancelled["participants"] == ["100"]
    run(scenario)


def test_pause_delete_and_tenant_scoping():
    async def scenario():
        service = EventService(Storage())
        event = await service.create(config().to_dict())
        with pytest.raises(ValueError):
            await EventService(Storage()).get(event["id"])
        await service.set_status(event["id"], 1, "paused")
        assert await service.materialize(event["id"]) == []
        await service.set_status(event["id"], 2, "deleted")
        assert await service.list() == []
        assert (await service.get(event["id"]))["status"] == "deleted"
    run(scenario)


def test_skill_lifecycle_schema_and_management_handlers():
    async def scenario():
        skill = create_skill()
        handlers = {}
        registration = SimpleNamespace(management=SimpleNamespace(expose=lambda name, handler: handlers.update({name: handler})),
            scheduler=SimpleNamespace(register_handler=MagicMock()))
        await skill.register(registration)
        ctx = SimpleNamespace(storage=Storage(), resources=None, scheduler=SimpleNamespace(upsert_job=AsyncMock(), remove_job=AsyncMock()))
        result = await handlers["event-manager.create.v1"](ctx, {**config().to_dict(), "requestId": "create-1"})
        event_id = result["event"]["id"]
        assert len((await handlers["event-manager.list.v1"](ctx, {}))["events"]) == 1
        editable = (await handlers["event-manager.get.v1"](ctx, {"eventId": event_id}))["event"]
        assert editable["name"] == "Raid" and editable["revision"] == 1
        await skill.start(ctx)
        await skill.stop(ctx)
        assert (await skill.health_check(ctx)).state == "degraded"
        assert ctx.scheduler.upsert_job.await_count == 1
        assert ctx.scheduler.remove_job.await_count == 1
        assert {o.value for o in skill.manifest.management_ui.sections[0].fields[0].collection.item_fields[1].options} == {"once", "recurring"}
    run(scenario)


def test_creation_request_id_is_idempotent_and_conflicting_reuse_fails():
    async def scenario():
        service = EventService(Storage())
        payload = {**config().to_dict(), "requestId": "request-123"}
        first = await service.create(payload)
        second = await service.create(payload)
        assert first["id"] == second["id"] == "request-123"
        assert len(await service.list()) == 1
        with pytest.raises(ManagementConflictError):
            await service.create({**payload, "name": "Different raid"})
    run(scenario)
