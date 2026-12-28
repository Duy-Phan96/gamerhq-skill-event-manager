"""Recurring events with an optional last date (GamerHQ #152)."""
import pytest

from gamerhq_skill_event_manager.domain import EventConfig
from gamerhq_skill_event_manager.service import COMPLETED_EVENT_RETENTION_SECONDS, EventService
from test_domain import timestamp as local_timestamp
from test_service import Storage, run


def timestamp(value):
    return local_timestamp(value, "UTC")


SERIES = {"name": "Raid", "kind": "recurring", "startDate": "2030-01-07", "localTime": "19:00",
          "timezone": "UTC", "weekdays": [0, 3], "visibility": "public"}


def series(**changes):
    return EventConfig.parse({**SERIES, **changes})


def test_series_without_last_date_keeps_its_stored_shape():
    assert "lastDate" not in series().to_dict()
    assert "lastDate" not in series(lastDate="").to_dict()
    assert series().last_instant() is None


def test_sessions_stop_after_the_last_date():
    event = series(lastDate="2030-01-16")
    after = timestamp("2030-01-06T00:00")
    assert event.occurrences(after=after, through=after + 60 * 86400) == [
        timestamp("2030-01-07T19:00"), timestamp("2030-01-10T19:00"), timestamp("2030-01-14T19:00")]
    assert event.last_instant() == timestamp("2030-01-14T19:00")
    assert event.preview(after)["summary"] == "Every Monday and Thursday at 19:00 (UTC) until 2030-01-16."
    assert event.preview(timestamp("2030-01-15T00:00"))["nextOccurrence"] is None
    # The last date itself still has its session; the first date always counts.
    assert series(lastDate="2030-01-17").last_instant() == timestamp("2030-01-17T19:00")
    assert series(startDate="2030-01-08", lastDate="2030-01-09").last_instant() == timestamp("2030-01-08T19:00")


@pytest.mark.parametrize("changes", [{"lastDate": "2030-01-06"}, {"lastDate": "31.01.2030"}, {"lastDate": 5},
                                     {"lastDate": None}, {"kind": "once", "weekdays": [], "lastDate": "2030-01-07"}])
def test_invalid_last_dates_are_refused(changes):
    with pytest.raises(ValueError):
        series(**changes)


def test_shortening_cancels_later_sessions_and_an_old_host_keeps_the_date():
    async def scenario():
        now = [timestamp("2030-01-06T00:00")]
        service = EventService(Storage(), clock=lambda: now[0])
        event = await service.create({**SERIES, "ownerId": "100"})
        await service.materialize(event["id"])
        planned = await service.occurrences(event["id"])
        assert len(planned) > 3
        changed = await service.update({**SERIES, "lastDate": "2030-01-10", "eventId": event["id"], "revision": event["revision"]})
        await service.materialize(event["id"])
        open_rows = [row for row in await service.occurrences(event["id"]) if row["status"] == "scheduled"]
        assert [row["startAt"] for row in open_rows] == [timestamp("2030-01-07T19:00"), timestamp("2030-01-10T19:00")]
        kept = await service.update({**SERIES, "name": "Raid 2", "eventId": event["id"], "revision": changed["revision"]})
        assert kept["config"]["lastDate"] == "2030-01-10"
        cleared = await service.update({**SERIES, "lastDate": "", "eventId": event["id"], "revision": kept["revision"]})
        assert "lastDate" not in cleared["config"]
        with pytest.raises(ValueError, match="no upcoming session"):
            await service.create({**SERIES, "startDate": "2029-12-31", "lastDate": "2030-01-03", "ownerId": "100"})
    run(scenario)


def test_finished_series_is_closed_72_hours_after_its_last_session():
    async def scenario():
        now = [timestamp("2030-01-06T00:00")]
        service = EventService(Storage(), clock=lambda: now[0])
        event = await service.create({**SERIES, "lastDate": "2030-01-10", "ownerId": "100"})
        await service.materialize(event["id"])
        for row in await service.occurrences(event["id"]):
            now[0] = row["startAt"]
            row = await service.transition(event["id"], row["startAt"], "active", revision=row["revision"])
            now[0] += 120 * 60
            await service.transition(event["id"], row["startAt"], "completed", revision=row["revision"])
        end = timestamp("2030-01-10T21:00")
        now[0] = end + COMPLETED_EVENT_RETENTION_SECONDS - 1
        assert (await service.expire_finished_once(event["id"]))["status"] == "active"
        now[0] += 1
        ended = await service.expire_finished_once(event["id"])
        assert ended["status"] == "deleted" and ended["deletionReason"] == "retention_expired"
    run(scenario)
