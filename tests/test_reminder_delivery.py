"""Portable reminder delivery reservations, no Discord or scheduler I/O."""
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from gamerhq_skill_event_manager import create_skill
from gamerhq_skill_event_manager.service import EventService
from test_domain import config, timestamp
from test_service import Storage, run

START = timestamp("2030-01-07T19:00")


def context(storage, actor=None, guild=1):
    return SimpleNamespace(storage=storage, actor_id=actor, guild_id=guild)


def request(item, target):
    return {key: item[key] for key in ("eventId", "startAt", "eventRevision", "occurrenceRevision")} | {"target": target}


async def fixture(storage, clock, **changes):
    service = EventService(storage, clock=clock)
    event = await service.create({**config(**({"remindersEnabled": True, "voiceEnabled": True,
        "voiceLeadMinutes": 15} | changes)).to_dict(), "ownerId": "10", "members": ["11"],
        "invited": ["20"], "requestId": "raid"})
    await service.materialize(event["id"])
    key = service.key(event["id"])
    event = await service.get(event["id"])
    await storage.compare_and_set(key, event, {**event, "chat": {
        "channelId": "100", "messageId": "200", "resourceKey": event["resourceKey"]}})
    return service


def test_reminders_due_only_in_configured_window_and_reserved_once_per_target():
    async def scenario():
        storage = Storage()
        now = START - 901
        await fixture(storage, lambda: now)
        with patch("gamerhq_skill_event_manager.service.time.time", side_effect=lambda: now):
            skill = create_skill()
            assert await skill.handle(context(storage), "reminders-due", {}) == {"reminders": []}
            now += 1
            item = (await skill.handle(context(storage), "reminders-due", {}))["reminders"][0]
            assert item["targets"] == ["chat", "10", "11"]
            assert item["card"]["messageId"] == "200"
            for target in item["targets"]:
                payload = request(item, target)
                assert (await skill.handle(context(storage), "reminder-claim", payload))["sendAuthorized"]
                assert not (await create_skill().handle(context(storage), "reminder-claim", payload))["sendAuthorized"]
            assert await skill.handle(context(storage), "reminders-due", {}) == {"reminders": []}
            assert len([key for key in storage.data if key.startswith("reminder.v2:")]) == 3
    run(scenario)


def test_reminder_denies_member_transport_foreign_tenant_stale_or_pending_invite():
    async def scenario():
        storage = Storage()
        now = START - 600
        await fixture(storage, lambda: now)
        with patch("gamerhq_skill_event_manager.service.time.time", return_value=now):
            skill = create_skill()
            for ctx in (context(storage, actor=10), context(storage, guild=0)):
                with pytest.raises(PermissionError):
                    await skill.handle(ctx, "reminders-due", {})
            assert await skill.handle(context(Storage(), guild=2), "reminders-due", {}) == {"reminders": []}
            item = (await skill.handle(context(storage), "reminders-due", {}))["reminders"][0]
            assert not (await skill.handle(context(storage), "reminder-claim", request(item, "20")))["sendAuthorized"]
            assert not (await skill.handle(context(storage), "reminder-claim",
                       {**request(item, "10"), "eventRevision": 999}))["sendAuthorized"]
            storage.data["effect.v1:raid"] = {"token": "pending"}
            assert not (await skill.handle(context(storage), "reminder-claim", request(item, "10")))["sendAuthorized"]
            assert not any(key.startswith("reminder.v2:") for key in storage.data)
    run(scenario)


def test_cancelled_paused_revoked_and_ended_reminder_rejected():
    async def scenario():
        storage = Storage()
        now = START - 600
        service = await fixture(storage, lambda: now)
        with patch("gamerhq_skill_event_manager.service.time.time", side_effect=lambda: now):
            skill = create_skill()
            item = (await skill.handle(context(storage), "reminders-due", {}))["reminders"][0]
            event = await service.get("raid")
            key = service.key("raid")
            await storage.compare_and_set(key, event, {**event, "revokedAccess": ["11"]})
            assert not (await skill.handle(context(storage), "reminder-claim", request(item, "11")))["sendAuthorized"]
            event = await service.get("raid")
            await storage.compare_and_set(key, event, {**event, "status": "paused"})
            assert not (await skill.handle(context(storage), "reminder-claim", request(item, "chat")))["sendAuthorized"]
            await storage.compare_and_set(key, {**event, "status": "paused"}, event)
            row = (await service.occurrences("raid"))[0]
            await service.transition("raid", row["startAt"], "cancelled", revision=row["revision"])
            assert not (await skill.handle(context(storage), "reminder-claim", request(item, "chat")))["sendAuthorized"]
            now = START + 1
            assert await skill.handle(context(storage), "reminders-due", {}) == {"reminders": []}
    run(scenario)


def test_zero_minute_lead_at_start_survives_scheduled_to_active_transition():
    async def scenario():
        storage = Storage()
        now = START - 1
        service = await fixture(storage, lambda: now, voiceLeadMinutes=0)
        with patch("gamerhq_skill_event_manager.service.time.time", side_effect=lambda: now):
            skill = create_skill()
            assert await skill.handle(context(storage), "reminders-due", {}) == {"reminders": []}
            now = START
            row = (await service.occurrences("raid"))[0]
            await service.transition("raid", row["startAt"], "active", revision=row["revision"])
            item = (await skill.handle(context(storage), "reminders-due", {}))["reminders"][0]
            assert item["sendBefore"] == START + 60
            assert (await skill.handle(context(storage), "reminder-claim", request(item, "chat")))["sendAuthorized"]
            now += 60
            assert await skill.handle(context(storage), "reminders-due", {}) == {"reminders": []}
    run(scenario)


def test_reminders_disabled_and_chat_disabled_are_independent():
    async def scenario():
        now = START - 30
        for enabled in (False, True):
            storage = Storage()
            await fixture(storage, lambda: now, remindersEnabled=enabled, chatEnabled=False, voiceEnabled=False)
            with patch("gamerhq_skill_event_manager.service.time.time", return_value=now):
                result = await create_skill().handle(context(storage), "reminders-due", {})
                if enabled:
                    assert result["reminders"][0]["targets"] == ["10", "11"]
                    assert result["reminders"][0]["card"] is None
                else:
                    assert result == {"reminders": []}
    run(scenario)
