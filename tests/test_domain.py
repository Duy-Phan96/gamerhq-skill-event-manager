from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from gamerhq_skill_event_manager.domain import EventConfig


def config(**changes):
    return EventConfig.parse({"name": "Raid", "kind": "recurring", "startDate": "2030-01-01",
        "localTime": "19:00", "timezone": "Europe/Berlin", "weekdays": [0, 2, 4], **changes})


def timestamp(value, zone="Europe/Berlin"):
    return int(datetime.fromisoformat(value).replace(tzinfo=ZoneInfo(zone)).timestamp())


@pytest.mark.parametrize("changes", [
    {"kind": "daily"}, {"weekdays": []}, {"weekdays": [True]}, {"weekdays": [7]},
    {"kind": "once"}, {"timezone": "Missing/Zone"}, {"localTime": "19:00+02:00"},
    {"localTime": "19:00:02"}, {"startDate": "2030-02-30"}, {"maxPlayers": True},
    {"name": " "}, {"visibility": "everyone"}, {"autoEnroll": "false"}, {"unknown": 1},
])
def test_invalid_configuration(changes):
    with pytest.raises(ValueError):
        config(**changes)


def test_weekday_preview():
    event = config(weekdays=[4, 0, 2, 0])
    assert event.weekdays == (0, 2, 4)
    preview = event.preview(timestamp("2030-01-06T20:00"))
    assert preview["summary"] == "Every Monday, Wednesday and Friday at 19:00 (Europe/Berlin)."
    assert preview["nextOccurrence"] == timestamp("2030-01-07T19:00")


def test_spring_gap_does_not_shift_subsequent_wall_time():
    event = config(startDate="2030-03-24", weekdays=[6], localTime="02:30")
    stamps = event.occurrences(after=timestamp("2030-03-23T00:00"), through=timestamp("2030-04-08T00:00"))
    values = [datetime.fromtimestamp(s, ZoneInfo(event.timezone)) for s in stamps]
    assert [(v.day, v.hour, v.minute) for v in values] == [(24, 2, 30), (31, 3, 0), (7, 2, 30)]


def test_fall_overlap_produces_one_first_fold():
    event = config(startDate="2030-10-27", weekdays=[6], localTime="02:30")
    stamps = event.occurrences(after=timestamp("2030-10-26T00:00"), through=timestamp("2030-10-28T00:00"))
    assert len(stamps) == 1
    assert datetime.fromtimestamp(stamps[0], ZoneInfo(event.timezone)).fold == 0


def test_rolling_horizon_survives_old_series():
    event = config(startDate="2000-01-01", weekdays=[0, 1, 2, 3, 4, 5, 6])
    assert len(event.occurrences(after=timestamp("2040-01-01T00:00"), through=timestamp("2040-01-29T00:00"))) == 28


def test_one_time_and_far_future_preview():
    event = config(kind="once", weekdays=[], startDate="2040-01-01")
    assert event.preview(timestamp("2030-01-01T00:00"))["nextOccurrence"] == timestamp("2040-01-01T19:00")
    assert event.preview(timestamp("2040-01-02T00:00"))["nextOccurrence"] is None


def test_calendar_date_skip_never_duplicates_occurrence():
    event = config(startDate="2011-12-29", weekdays=list(range(7)), timezone="Pacific/Apia")
    stamps = event.occurrences(after=timestamp("2011-12-28T00:00", "Pacific/Apia"),
        through=timestamp("2012-01-02T00:00", "Pacific/Apia"))
    assert len(stamps) == len(set(stamps)) == 3
