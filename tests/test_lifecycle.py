import asyncio
from unittest.mock import patch

import pytest
from skill_runtime import ManagementConflictError

from gamerhq_skill_event_manager.service import EventService
from gamerhq_skill_event_manager.skill import EventManagerSkill
from test_domain import config, timestamp
from test_service import Storage


def test_attendance_is_occurrence_local_and_terminal_state_is_preserved():
    async def scenario():
        service = EventService(Storage(), clock=lambda: timestamp("2030-01-06T00:00"))
        event = await service.create({**config(autoEnroll=True).to_dict(), "members": ["100", "200"]})
        rows = await service.materialize(event["id"])
        first = rows[0]
        active = await service.transition(event["id"], first["startAt"], "active", revision=1)
        assert active["revision"] == 2
        with pytest.raises(ValueError):
            await service.transition(event["id"], first["startAt"], "completed", revision=2, attendance=["300"])
        completed = await service.transition(event["id"], first["startAt"], "completed", revision=2, attendance=["100"])
        assert completed["attendance"] == ["100"]
        with pytest.raises(ValueError):
            await service.transition(event["id"], first["startAt"], "active", revision=3)
        assert (await service.occurrences(event["id"]))[1]["attendance"] == []
    asyncio.run(scenario())


def test_scheduler_does_not_cancel_a_session_when_the_event_resumes_mid_tick():
    async def scenario():
        now = timestamp("2030-01-06T00:00")
        service = EventService(Storage(), clock=lambda: now)
        event = await service.create(config().to_dict())
        first = (await service.materialize(event["id"]))[0]
        paused = await service.set_status(event["id"], event["revision"], "paused")
        now = first["startAt"]
        read_occurrences = service.occurrences

        async def resume_before_read(event_id):
            await service.set_status(event_id, paused["revision"], "active")
            return await read_occurrences(event_id)

        skill = EventManagerSkill()
        with patch.object(service, "occurrences", side_effect=resume_before_read):
            with pytest.raises(ManagementConflictError, match="Event changed"):
                await skill.tick_event(service, paused, None)
        assert (await service.occurrences(event["id"]))[0]["status"] == "scheduled"

        await skill.tick_event(service, await service.get(event["id"]), None)
        assert (await service.occurrences(event["id"]))[0]["status"] == "active"

    asyncio.run(scenario())


@pytest.mark.parametrize("concurrent_change", ["edit", "pause", "delete", "scheduler"])
def test_scheduler_rechecks_event_and_occurrence_in_the_write_transaction(concurrent_change):
    async def scenario():
        now = timestamp("2030-01-06T00:00")
        storage = Storage()
        service = EventService(storage, clock=lambda: now)
        event = await service.create(config().to_dict())
        event_id = event["id"]
        first = (await service.materialize(event_id))[0]
        now = first["startAt"]
        key = "occurrence.v2:" + first["id"]
        transact = storage.transact

        async def change_before_commit(*, checks, writes):
            if writes.get(key, {}).get("status") == "active":
                with patch.object(storage, "transact", new=transact):
                    if concurrent_change == "edit":
                        await service.update({**event["config"], "eventId": event_id,
                                              "revision": event["revision"], "name": "Renamed"})
                    elif concurrent_change == "scheduler":
                        await EventManagerSkill().tick_event(service, event, None)
                    else:
                        status = "paused" if concurrent_change == "pause" else "deleted"
                        await service.set_status(event_id, event["revision"], status)
            return await transact(checks=checks, writes=writes)

        with patch.object(storage, "transact", side_effect=change_before_commit):
            with pytest.raises(ManagementConflictError, match="Occurrence changed"):
                await EventManagerSkill().tick_event(service, event, None)

        row = await storage.get(key)
        if concurrent_change == "scheduler":
            assert (row["status"], row["revision"]) == ("active", 2)
        elif concurrent_change == "delete":
            assert (row["status"], row["revision"]) == ("cancelled", 2)
        else:
            assert (row["status"], row["revision"]) == ("scheduled", 1)

    asyncio.run(scenario())
