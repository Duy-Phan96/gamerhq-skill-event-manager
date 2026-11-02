import copy

import pytest

from gamerhq_skill_event_manager.migration import reconciliation_plan


def snapshot():
    return {"schemaVersion": "event-manager-v1-export.1", "series": [
        {"id": 7, "guild_id": 1, "first_start_at": 1894010400, "timezone_name": "Europe/Berlin",
         "frequency": "daily", "visibility": "private", "occurrence_limit": 12}],
        "events": [
            {"id": 10, "guild_id": 1, "series_id": 7, "start_at": 1894010400, "private_channel_id": 100, "visibility": "private"},
            {"id": 11, "guild_id": 1, "series_id": 7, "start_at": 1894096800, "private_channel_id": 101, "visibility": "public"},
            {"id": 12, "guild_id": 2, "series_id": None, "start_at": 1894010400, "private_channel_id": 200, "visibility": "private"}],
        "members": [{"event_id": 10, "user_id": 50, "status": "joined"}],
        "messages": [{"event_id": 10, "message_id": 123, "channel_id": 100}],
        "voiceNotifications": [{"event_id": 10, "user_id": 50, "sent_at": 100}],
        "timeProposals": [{"event_id": 10, "user_id": 50, "proposed_start_at": 123}]}


def test_reconciliation_preserves_all_source_data_and_never_deletes():
    source = snapshot()
    original = copy.deepcopy(source)
    plan = reconciliation_plan(source)
    assert source == original == plan["sourceSnapshot"]
    assert plan["dryRun"] and not plan["cutoverAllowed"] and not plan["deleteChannels"]
    series = next(row for row in plan["definitions"] if row["kind"] == "recurring")
    assert series["legacyEventIds"] == [10, 11]
    assert series["selectedChannelId"] is None
    assert series["weekdays"] == list(range(7))
    assert {row["reason"] for row in plan["manualReview"]} == {"multiple_channels", "visibility_conflict", "legacy_end_policy"}
    assert reconciliation_plan(source) == plan


def test_guild_scoping_and_orphan_series():
    source = snapshot()
    source["events"].append({"id": 13, "guild_id": 2, "series_id": 7, "start_at": 1894010400})
    plan = reconciliation_plan(source)
    series = next(row for row in plan["definitions"] if row["kind"] == "recurring")
    assert series["legacyEventIds"] == [10, 11]
    assert any(row["reason"] == "orphan_series" and row["guildId"] == "2" for row in plan["manualReview"])


def test_ambiguous_or_invalid_source_is_rejected():
    source = snapshot()
    source["events"].append(copy.deepcopy(source["events"][0]))
    with pytest.raises(ValueError):
        reconciliation_plan(source)
    with pytest.raises(ValueError):
        reconciliation_plan({"schemaVersion": "unknown"})
