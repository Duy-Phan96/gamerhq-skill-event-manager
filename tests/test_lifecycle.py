import asyncio
from types import SimpleNamespace

import pytest

from gamerhq_skill_event_manager.service import EventService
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
