"""Owner 2026-12-22: one Join on a public recurring event registers for every session."""
import pytest

from gamerhq_skill_event_manager.service import EventService
from test_domain import config, timestamp
from test_service import Storage, run


def public(**changes):
    return {**config(**{"startDate": "2030-01-03", "visibility": "public", "maxPlayers": 5, **changes}).to_dict(), "ownerId": "10"}


def test_join_on_public_recurring_event_registers_for_all_sessions():
    async def scenario():
        service = EventService(Storage(), clock=lambda: timestamp("2030-01-03T10:00"))
        eid = (await service.create(public()))["id"]
        message = await service.attendance_action(eid, "20", "join")
        assert "all upcoming sessions" in message
        event = await service.get(eid)
        assert "20" in event["members"]
        await service.materialize(eid)
        rows = [r for r in await service.occurrences(eid) if r["status"] == "scheduled"]
        assert len(rows) > 2 and all("20" in r["participants"] for r in rows)
        # Leave skips one session only; the member stays registered for the rest.
        assert await service.attendance_action(eid, "20", "leave") == "You left the next session."
        rows = sorted((r for r in await service.occurrences(eid) if r["status"] == "scheduled"), key=lambda r: r["startAt"])
        assert "20" not in rows[0]["participants"] and all("20" in r["participants"] for r in rows[1:])
        assert "20" in (await service.get(eid))["members"]
        # Joining again re-adds the skipped session without duplicating membership.
        assert await service.attendance_action(eid, "20", "join") == "You joined the next session."
        assert (await service.get(eid))["members"].count("20") == 1
    run(scenario)


def test_leave_permanently_then_join_again():
    async def scenario():
        service = EventService(Storage(), clock=lambda: timestamp("2030-01-03T10:00"))
        eid = (await service.create(public()))["id"]
        await service.attendance_action(eid, "20", "join")
        event = await service.get(eid)
        await service.attendance_action(eid, "20", "leave-series", revision=event["revision"])
        assert "20" not in (await service.get(eid))["members"]
        assert not any("20" in r["participants"] for r in await service.occurrences(eid) if r["status"] == "scheduled")
        assert "all upcoming sessions" in await service.attendance_action(eid, "20", "join")
        assert "20" in (await service.get(eid))["members"]
        rows = [r for r in await service.occurrences(eid) if r["status"] == "scheduled"]
        assert rows and all("20" in r["participants"] and "20" not in r.get("optOut", ()) for r in rows)
    run(scenario)


@pytest.mark.parametrize("changes", [{"kind": "once"}, {"visibility": "private"}])
def test_one_time_and_private_events_keep_session_join(changes):
    async def scenario():
        service = EventService(Storage(), clock=lambda: timestamp("2030-01-03T10:00"))
        payload = {**public(), **changes}
        if changes.get("kind") == "once":
            payload["weekdays"] = []
        payload["members"] = ["20"] if changes.get("visibility") == "private" else []
        eid = (await service.create(payload))["id"]
        actor = "20" if changes.get("visibility") == "private" else "30"
        before = (await service.get(eid))["members"]
        await service.attendance_action(eid, actor, "join")
        assert (await service.get(eid))["members"] == before
    run(scenario)


def test_full_future_session_reports_full():
    async def scenario():
        service = EventService(Storage(), clock=lambda: timestamp("2030-01-03T10:00"))
        eid = (await service.create(public(maxPlayers=2)))["id"]
        await service.attendance_action(eid, "20", "join")
        with pytest.raises(ValueError, match="full"):
            await service.attendance_action(eid, "30", "join")
    run(scenario)
