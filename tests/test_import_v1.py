import copy
import json

import pytest

from gamerhq_skill_event_manager.import_v1 import build_import, digest


def snapshot():
    return {"schemaVersion": "event-manager-v1-export.1", "series": [{"id": 7, "guild_id": 1, "host_id": 10,
        "title": "Raid", "frequency": "weekly", "weekdays": [], "first_start_at": 2000000000,
        "timezone_name": "Europe/Berlin", "max_players": 5, "visibility": "private", "status": "active", "occurrence_limit": 4}],
        "events": [{"id": 12, "guild_id": 1, "host_id": 10, "title": "Raid", "series_id": 7,
            "start_at": 2000000000, "max_players": 5, "visibility": "private", "status": "scheduled", "private_channel_id": 100,
            "channel_id": 100, "message_id": 200, "share_token": "synthetic-fixture-code", "share_enabled": 1}],
        "members": [{"event_id": 12, "user_id": 10, "status": "joined"}, {"event_id": 12, "user_id": 20, "status": "invited"}],
        "messages": [{"event_id": 12, "channel_id": 100, "message_id": 200}],
        "voiceNotifications": [{"event_id": 12, "user_id": 10, "sent_at": 123}],
        "timeProposals": [{"id": 1, "event_id": 12, "proposer_id": 10, "start_at": 2000000010, "status": "PENDING"}]}


def test_native_import_retains_all_six_tables_and_references_without_carrying_attendance():
    source = snapshot()
    before = copy.deepcopy(source)
    plan = build_import(source, guild_id=1)
    assert source == before and plan["sourceHash"] == digest(source)
    assert digest(plan["writes"]) == plan["targetHash"] and not plan["deleteChannels"]
    event = plan["writes"]["event.v2:series-7"]
    occurrence = plan["writes"]["occurrence.v2:series-7:2000000000"]
    assert event["members"] == ["10"] and event["invited"] == ["20"]
    assert event["legacyRecurrence"]["occurrenceLimit"] == 4
    assert occurrence["legacyEventId"] == 12 and occurrence["participants"] == ["10"] and occurrence["attendance"] == []
    assert plan["writes"]["legacy-reference.v1:12"]["eventId"] == "series-7"
    for table, rows in source.items():
        if isinstance(rows, list):
            assert [plan["writes"][f"legacy.v1:{table}:{index}"] for index in range(len(rows))] == rows


def test_cross_tenant_or_orphan_relations_cannot_enter_a_batch():
    source = snapshot()
    source["members"].append({"event_id": 99, "user_id": 50, "status": "joined"})
    with pytest.raises(ValueError, match="relation"):
        build_import(source, guild_id=1)
    with pytest.raises(ValueError, match="tenant"):
        build_import(snapshot(), guild_id=2)


def test_populated_multi_series_archive_retains_permissions_history_and_every_mapping():
    template = snapshot()
    source = {"schemaVersion": template["schemaVersion"], **{table: [] for table in
        ("series", "events", "members", "messages", "voiceNotifications", "timeProposals")}}
    decisions = {}
    for series_id in range(1, 11):
        series = {**copy.deepcopy(template["series"][0]), "id": series_id, "occurrence_limit": 30}
        source["series"].append(series)
        for index in range(30):
            ident = series_id * 100 + index
            stamp = 2000000000 + index * 7 * 86400
            source["events"].append({**copy.deepcopy(template["events"][0]), "id": ident, "series_id": series_id,
                "start_at": stamp, "status": "completed" if index < 20 else "scheduled",
                "private_channel_id": ident + 10000, "channel_id": ident + 10000, "message_id": ident + 20000,
                "share_token": f"synthetic-{ident}"})
            for user_id, status in ((10, "joined"), (20, "invited"), (30, "excluded")):
                source["members"].append({"event_id": ident, "user_id": user_id, "status": status})
            source["messages"].append({"event_id": ident, "channel_id": ident + 10000, "message_id": ident + 20000})
            source["voiceNotifications"].append({"event_id": ident, "user_id": 10, "sent_at": stamp - 900})
            source["timeProposals"].append({"id": ident, "event_id": ident, "proposer_id": 10, "start_at": stamp + 900,
                "status": "ACCEPTED" if index < 20 else "PENDING"})
        decisions[f"legacy-series-{series_id}"] = {"channelId": series_id * 100 + 20 + 10000}
    with pytest.raises(ValueError, match="channel"):
        build_import(source, guild_id=1)
    before = copy.deepcopy(source)
    plan = build_import(source, guild_id=1, decisions=decisions, now=2000000000 + 20 * 7 * 86400 - 60)
    assert source == before and not plan["deleteChannels"]
    assert plan["writes"]["migration.v1"]["counts"] == {key: len(value) for key, value in source.items() if isinstance(value, list)}
    assert len([key for key in plan["writes"] if key.startswith("occurrence.v2:")]) == 300
    for table, rows in source.items():
        if isinstance(rows, list):
            assert [plan["writes"][f"legacy.v1:{table}:{index}"] for index in range(len(rows))] == rows
    for row in source["events"]:
        alias = plan["writes"][f"legacy-reference.v1:{row['id']}"]
        occurrence = plan["writes"][f"occurrence.v2:{alias['eventId']}:{alias['startAt']}"]
        assert occurrence["legacy"] == row and occurrence["participants"] == ["10"]
        assert occurrence["legacyMembers"][-1]["status"] == "excluded"
    assert max(len(json.dumps(value).encode()) for value in plan["writes"].values()) < 65536
