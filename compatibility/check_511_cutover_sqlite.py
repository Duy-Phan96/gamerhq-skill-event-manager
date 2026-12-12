"""Qualification-only installed-wheel seam; no live data or Gateway."""
import asyncio
from datetime import datetime, timezone
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import gamerhq_skill_event_manager
from gamerhq_skill_event_manager.completion import CompletionService
from gamerhq_skill_event_manager.completion_cutover_review import inspect_legacy_completion
from gamerhq_skill_event_manager.domain import EventConfig
from gamerhq_skill_event_manager.service import EventService

from database import db
from hosts.gamerhq.skill_host import CapabilityPermissions, GamerHQSkillStorage


def stamp(day, hour=0):
    return int(datetime(2030, 1, day, hour, tzinfo=timezone.utc).timestamp())


EPOCH = stamp(8)
NOW = stamp(10)


def store(guild, skill="event-manager"):
    return GamerHQSkillStorage(guild_id=guild, skill_id=skill,
        permissions=CapabilityPermissions(("storage.skill", "storage.atomic")))


async def issue_old_receipt(storage, guild, event_id, day, *, acknowledge=False):
    clock = [stamp(day-1)]
    service = EventService(storage, clock=lambda: clock[0])
    config = EventConfig.parse({"name": "Fixture", "kind": "once",
        "startDate": f"2030-01-{day:02d}", "localTime": "19:00",
        "timezone": "UTC", "weekdays": []})
    event = await service.create({**config.to_dict(), "ownerId": "100",
        "members": ["100", "200"], "requestId": event_id}, official=True)
    row, = await service.materialize(event["id"])
    clock[0] = row["startAt"]
    row = await service.transition(event["id"], row["startAt"], "active",
        revision=row["revision"])
    clock[0] = row["startAt"] + event["config"]["durationMinutes"]*60
    row = await service.transition(event["id"], row["startAt"], "completed",
        revision=row["revision"])
    ctx = SimpleNamespace(guild_id=guild, actor_id=100, storage=storage,
        management_authority=SimpleNamespace(allows=AsyncMock(return_value=True)))
    producer = CompletionService(service)
    result = await producer.handle(ctx, "completion-confirm", {
        "eventId": event["id"], "startAt": row["startAt"],
        "eventRevision": event["revision"], "revision": row["revision"],
        "attendance": ["100", "200"], "hostSuccessful": True})
    if acknowledge:
        await producer.handle(SimpleNamespace(guild_id=guild, actor_id=None),
            "completion-ack", {"receiptId": result["receiptId"]})
    return result["receiptId"]


def rows():
    with sqlite3.connect(str(db.DB_PATH)) as conn:
        return conn.execute("SELECT guild_id, skill_id, storage_key, value_json, updated_at "
            "FROM skill_storage ORDER BY guild_id, skill_id, storage_key").fetchall()


async def inspect(guild, **changes):
    return await inspect_legacy_completion(store(guild), **{
        "guild_id": guild, "epoch": EPOCH, "now": NOW, "quiesced": True, **changes})


def test_actual_legacy_producer_sqlite_audit_and_backup_restore():
    assert not Path(gamerhq_skill_event_manager.__file__).resolve().is_relative_to(Path.cwd())

    async def seed_and_check():
        pending = await issue_old_receipt(store(1), 1, "same-event", 7)
        await issue_old_receipt(store(1), 1, "post-epoch", 8, acknowledge=True)
        await issue_old_receipt(store(2), 2, "same-event", 7, acknowledge=True)
        # Foreign Skill namespace must not enter audit even within same guild.
        await store(1, "progression").set("completion.v1:foreign:1", {"bad": True})
        before = rows()
        result = await inspect(1)
        assert result["counts"] == {"scannedKeys": 3, "legacyPending": 1,
            "legacyAcknowledged": 0, "postEpochPending": 0, "postEpochAcknowledged": 1,
            "inconsistentReceipts": 0, "inconsistentPointers": 0}
        assert set(result["blockers"]) == {"legacy-delivery-unreconciled", "post-epoch-legacy-receipt"}
        assert (await inspect(2))["state"] == "review-required"
        assert not (await inspect(1, max_keys=2))["scanComplete"]
        assert rows() == before
        # A fresh service simulates an independent process after restart.
        service = EventService(store(1), clock=lambda: NOW)
        producer = CompletionService(service)
        await producer.handle(SimpleNamespace(guild_id=1, actor_id=None),
            "completion-ack", {"receiptId": pending})
        after_ack = rows()
        expected = await inspect(1)
        assert expected["counts"]["legacyAcknowledged"] == 1
        assert expected["blockers"] == ("post-epoch-legacy-receipt",)
        assert (await inspect(1, epoch=NOW))["state"] == "review-required"
        assert rows() == after_ack
        return after_ack, expected

    with TemporaryDirectory() as directory:
        source = Path(directory) / "source.db"
        restored = Path(directory) / "restored.db"
        with patch.object(db, "DB_PATH", source):
            db.init_db()
            expected_rows, expected = asyncio.run(seed_and_check())
            # SQLite backup API copies a disposable, quiescent test DB.
            with sqlite3.connect(str(source)) as src, sqlite3.connect(str(restored)) as dst:
                src.backup(dst)
            assert rows() == expected_rows
        with patch.object(db, "DB_PATH", restored):
            assert rows() == expected_rows
            assert asyncio.run(inspect(1)) == expected
            assert asyncio.run(inspect(2))["state"] == "review-required"
            assert rows() == expected_rows
            # Deliberately corrupt only the disposable restored copy.
            async def corrupt():
                await store(1).set("completion-pending.v1:orphan:1894060800",
                                  {"receiptId": "orphan:1894060800"})
                before = rows()
                report = await inspect(1)
                assert report["counts"]["inconsistentPointers"] == 1
                assert "completion-state-inconsistent" in report["blockers"]
                assert rows() == before
            asyncio.run(corrupt())
        with patch.object(db, "DB_PATH", source):
            assert rows() == expected_rows
            assert asyncio.run(inspect(1)) == expected
