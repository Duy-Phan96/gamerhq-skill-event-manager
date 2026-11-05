import pytest

from gamerhq_skill_event_manager.service import EventService
from test_domain import config, timestamp
from test_service import Storage, run


def test_independent_first_and_recurring_weekdays_remain_stable_after_restart():
    async def scenario():
        storage = Storage()
        clock = lambda: timestamp("2030-01-03T10:00")
        service = EventService(storage, clock=clock)
        event = await service.create(config(startDate="2030-01-03").to_dict())
        expected = [timestamp("2030-01-03T19:00"), timestamp("2030-01-04T19:00"), timestamp("2030-01-07T19:00")]
        assert event["firstOccurrence"] == expected[0]
        assert event["upcomingOccurrences"] == expected
        rows = await service.materialize(event["id"])
        assert [row["startAt"] for row in rows[:3]] == expected
        restarted = EventService(storage, clock=clock)
        assert not await restarted.materialize(event["id"])
        assert await restarted.occurrences(event["id"]) == rows
        friday = await service.create(config(startDate="2030-01-04").to_dict())
        matching = await service.materialize(friday["id"])
        assert [row["startAt"] for row in matching].count(expected[1]) == 1
    run(scenario)


def test_old_series_keeps_first_matching_weekday_until_explicit_schedule_edit():
    async def scenario():
        storage = Storage()
        service = EventService(storage, clock=lambda: timestamp("2030-01-03T10:00"))
        event = await service.create(config(startDate="2030-01-03").to_dict())
        storage.data[service.key(event["id"])].pop("independentFirst")
        old_rows = await service.materialize(event["id"])
        first = old_rows[0]
        assert first["startAt"] == timestamp("2030-01-04T19:00")
        edited = await service.update({**event["config"], "eventId": event["id"], "revision": 1, "name": "New title"})
        assert edited["firstOccurrence"] is None
        assert [row["id"] for row in await service.occurrences(event["id"])] == [row["id"] for row in old_rows]
    run(scenario)


def test_one_time_creation_retry_after_start_resolves_the_same_event():
    async def scenario():
        now = timestamp("2030-01-03T10:00")
        service = EventService(Storage(), clock=lambda: now)
        payload = {**config(kind="once", startDate="2030-01-03", weekdays=[]).to_dict(),
                   "ownerId": "10", "requestId": "once-retry"}
        await service.create(payload)
        now = timestamp("2030-01-03T20:00")
        assert (await service.create(payload))["id"] == "once-retry"
        with pytest.raises(ValueError, match="future"):
            await service.create({**payload, "requestId": "new-request"})
    run(scenario)


def test_host_member_invitee_and_opt_out_semantics_survive_pause_edit_and_restart():
    async def scenario():
        storage = Storage()
        clock = lambda: timestamp("2030-01-03T10:00")
        service = EventService(storage, clock=clock)
        event = await service.create({**config(startDate="2030-01-03", maxPlayers=4).to_dict(),
                                      "ownerId": "10", "members": ["20"], "invited": ["30"]})
        event_id = event["id"]
        rows = await service.materialize(event_id)
        first, second = rows[:2]
        assert all(row["participants"] == ["10", "20"] for row in rows)
        with pytest.raises(PermissionError):
            await service.attendance_action(event_id, "40", "join")
        assert "already" in await service.attendance_action(event_id, "10", "join")
        with pytest.raises(PermissionError):
            await service.attendance_action(event_id, "30", "join")
        assert (await service.respond_to_invitation(event_id, "30", revision=1, accept=True))["state"] == "accepted"
        await service.set_status(event_id, 2, "paused")
        with pytest.raises(ValueError, match="currently paused"):
            await service.attendance_action(event_id, "30", "join")
        assert "left" in await service.attendance_action(event_id, "10", "leave")
        assert "not registered" in await service.attendance_action(event_id, "10", "leave")
        await service.set_status(event_id, 3, "active")
        await service.update({**event["config"], "eventId": event_id, "revision": 4, "members": ["20", "30", "50"]})
        restarted = EventService(storage, clock=clock)
        await restarted.materialize(event_id)
        current, next_row = (await restarted.occurrences(event_id))[:2]
        assert current["id"] == first["id"] and current["participants"] == ["20", "30", "50"]
        assert next_row["id"] == second["id"] and next_row["participants"] == ["10", "20", "30", "50"]
        assert "joined" in await restarted.attendance_action(event_id, "10", "join")
        assert "future sessions" in await restarted.attendance_action(event_id, "20", "leave-series")
        assert all("20" not in row["participants"] for row in await restarted.occurrences(event_id))
    run(scenario)


def test_upgrade_enrolls_untouched_future_rosters_and_retains_ambiguous_old_exceptions():
    async def scenario():
        storage = Storage()
        service = EventService(storage, clock=lambda: timestamp("2030-01-03T10:00"))
        event = await service.create({**config().to_dict(), "ownerId": "10", "members": ["20"]})
        rows = await service.materialize(event["id"])
        for index, row in enumerate(rows[:2]):
            stored = storage.data["occurrence.v2:" + row["id"]]
            stored.pop("enrollmentPolicy")
            stored.update(participants=[], revision=index + 1)
        await service.materialize(event["id"])
        first, second = (await service.occurrences(event["id"]))[:2]
        assert first["participants"] == ["10", "20"]
        assert second["participants"] == []
    run(scenario)


def test_restoring_a_weekday_does_not_reinstate_removed_private_members():
    async def scenario():
        service = EventService(Storage(), clock=lambda: timestamp("2030-01-03T10:00"))
        event = await service.create({**config(startDate="2030-01-03", weekdays=[0, 4]).to_dict(),
                                      "ownerId": "10", "members": ["20"]})
        event_id = event["id"]
        _, friday, *_ = await service.materialize(event_id)
        assert friday["participants"] == ["10", "20"]
        monday = await service.update({**event["config"], "eventId": event_id, "revision": 1, "weekdays": [0]})
        await service.update({**monday["config"], "eventId": event_id, "revision": 2, "members": ["30"]})
        await service.update({**event["config"], "eventId": event_id, "revision": 3})
        await service.materialize(event_id)
        restored = next(row for row in await service.occurrences(event_id) if row["id"] == friday["id"])
        assert restored["status"] == "scheduled"
        assert restored["participants"] == ["10", "30"]
    run(scenario)


def test_cancelled_session_stays_cancelled_and_event_end_preserves_completed_attendance():
    async def scenario():
        storage = Storage()
        service = EventService(storage, clock=lambda: timestamp("2030-01-03T10:00"))
        event = await service.create({**config().to_dict(), "ownerId": "10"})
        first, second, *_ = await service.materialize(event["id"])
        active = await service.transition(event["id"], first["startAt"], "active", revision=1)
        completed = await service.transition(event["id"], first["startAt"], "completed", revision=active["revision"], attendance=["10"])
        await service.transition(event["id"], second["startAt"], "cancelled", revision=1)
        await service.materialize(event["id"])
        await service.set_status(event["id"], 1, "deleted")
        assert not await service.materialize(event["id"])
        rows = await service.occurrences(event["id"])
        assert rows[0] == completed
        assert all(row["status"] == "cancelled" for row in rows[1:])
    run(scenario)


def test_disabled_reminders_do_not_reserve_delivery_and_voice_has_its_own_lead_time():
    async def scenario():
        service = EventService(Storage(), clock=lambda: timestamp("2030-01-03T10:00"))
        event = await service.create({**config(remindersEnabled=False, voiceEnabled=True,
                                               voiceOpenLeadMinutes=30, voiceLeadMinutes=5).to_dict(), "ownerId": "10"})
        row = (await service.materialize(event["id"]))[0]
        assert not await service.claim_reminder(event["id"], row["startAt"], "10")
        assert event["config"]["voiceEnabled"] and event["config"]["voiceOpenLeadMinutes"] == 30
    run(scenario)
