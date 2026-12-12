"""Three-component offline test seam. NEVER register these fake routes.

Both installed candidate wheels and real tenant-scoped Host SQLite are used.
The small test-only facade below models the proposed dispatch boundary;
it is not a trusted runtime admission implementation.
"""
import asyncio
from copy import deepcopy
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import discord
import pytest

from database import db
from hosts.gamerhq.event_voice_observations import EventVoiceObservations, OccurrenceVoiceAuthority
from hosts.gamerhq.skill_host import CapabilityPermissions, GamerHQSkillStorage
from hosts.gamerhq.skill_runtime import GamerHQSkillRuntime
from hosts.gamerhq.skill_packages import load_external_skill_packages
from services import progression_appreciation as bridge
from services.progression_member_ui import appreciation_stats_embed
from gamerhq_skill_event_manager import create_skill as event_factory
from gamerhq_skill_event_manager.appreciation import AppreciationLedger, private_appreciation_stats
from gamerhq_skill_event_manager.presence import PresenceLedger
from gamerhq_skill_event_manager.service import EventService
from gamerhq_skill_xp_progression import create_skill as progression_factory

START = 1700000000
EPOCH = START - 600
GIVER = 11
RECIPIENTS = tuple(range(21, 42))


def storage(guild, skill):
    return GamerHQSkillStorage(guild_id=guild, skill_id=skill,
        permissions=CapabilityPermissions(("storage.skill", "storage.atomic")))


def context(guild, actor=None):
    return SimpleNamespace(guild_id=guild, actor_id=actor, storage=storage(guild, "progression"),
        audit=SimpleNamespace(write=AsyncMock()))


def actual_manifest_ids(skill):
    return {entry.id for entry in skill.manifest.management_apis.exposes}


class OfflineFacade:
    """Only this test supplies proposed dispatch; no Runtime router mutation."""
    def __init__(self, clock):
        self.clock = clock
        self.xp = progression_factory()
        self.ctx = context(1)
        self.ledger = AppreciationLedger(EventService(storage(1, "event-manager"), clock=clock), guild=1)
        self.lose_award = True
        self.lose_ack = True
        self.awards = []
        self.manifests = {
            bridge.EVENT_SKILL: SimpleNamespace(permissions=("storage.atomic",),
                management_apis=SimpleNamespace(exposes=[SimpleNamespace(id=x)
                    for x in (bridge.PENDING, bridge.ACK)])),
            bridge.XP_SKILL: SimpleNamespace(permissions=("storage.atomic",),
                management_apis=SimpleNamespace(exposes=[SimpleNamespace(id=x)
                    for x in (bridge.AWARD, bridge.CONFIG)])),
        }
        self.registry = SimpleNamespace(contains=lambda s: s in self.manifests,
            get=lambda s: SimpleNamespace(manifest=self.manifests[s]))

    async def status(self, *, guild_id, skill_id):
        assert guild_id == 1 and skill_id in self.manifests
        return SimpleNamespace(installed=True, enabled=True, running=True)

    async def call_management(self, *, guild_id, skill_id, contract_id, payload):
        assert guild_id == 1
        if contract_id == bridge.CONFIG and skill_id == bridge.XP_SKILL:
            return await self.xp.get_config(self.ctx, payload)
        if contract_id == bridge.PENDING and skill_id == bridge.EVENT_SKILL:
            assert set(payload) == {"after", "limit", "epoch"} and payload["epoch"] == EPOCH
            return await self.ledger.pending(after=payload["after"], limit=payload["limit"])
        if contract_id == bridge.AWARD and skill_id == bridge.XP_SKILL:
            result = await self.xp.record_appreciation_receipt(self.ctx, payload)
            self.awards.append(result)
            if self.lose_award:
                self.lose_award = False
                raise TimeoutError("fixture lost committed XP response")
            return result
        if contract_id == bridge.ACK and skill_id == bridge.EVENT_SKILL:
            assert payload["epoch"] == EPOCH
            accepted = await self.ledger.acknowledge(payload["receiptId"], terminal=payload["terminal"])
            if self.lose_ack:
                self.lose_ack = False
                raise TimeoutError("fixture lost committed acknowledgement")
            return {"receiptId": payload["receiptId"], "acknowledged": accepted}
        raise AssertionError("Unexpected qualification dispatch")


async def snapshot():
    with sqlite3.connect(str(db.DB_PATH)) as conn:
        return conn.execute("SELECT guild_id, skill_id, storage_key, value_json, updated_at "
            "FROM skill_storage ORDER BY guild_id, skill_id, storage_key").fetchall()


def test_actual_wheels_thanks_cap_retry_restore_and_privacy():
    async def scenario():
        current = START
        # The real registered packages must not advertise any proposed
        # actorless routes. No fake registration in the actual Runtime.
        event_ids = actual_manifest_ids(event_factory())
        xp_ids = actual_manifest_ids(progression_factory())
        assert not {bridge.PENDING, bridge.ACK} & event_ids
        assert bridge.AWARD not in xp_ids
        actual_bot = SimpleNamespace(get_guild=lambda _: None)
        actual_runtime = GamerHQSkillRuntime(actual_bot)
        actual_bot.skill_runtime = actual_runtime
        assert set(load_external_skill_packages(actual_runtime, ("event-manager", "progression")).loaded) == {"event-manager", "progression"}
        await actual_runtime.register_all()
        assert not bridge.supports_delivery(actual_bot)
        db.set_setting(bridge.activation_key(1), EPOCH)
        assert await bridge.deliver_page(actual_bot, SimpleNamespace(id=1), now=START) == ""

        skill = progression_factory()
        ctx = context(1)
        original = (await skill.get_config(ctx, {}))["config"]
        config = deepcopy(original)
        config["achievements"] = []
        config["rewards"] = []
        config["appreciationXp"] = {"enabled": True, "epoch": EPOCH, "xp": 5, "dailyCap": 100}
        await skill.update_config(ctx, {"config": config, "expectedRevision": original["revision"]})
        es = storage(1, "event-manager")
        ids = (GIVER, *RECIPIENTS)
        strings = [str(x) for x in ids]
        occurrence = f"thanks-fixture:{START}"
        event = {"id": "thanks-fixture", "status": "active", "revision": 1,
                 "members": strings, "ownerId": str(GIVER),
                 "config": {"voiceEnabled": True, "durationMinutes": 120}}
        row = {"id": occurrence, "startAt": START, "status": "active", "revision": 1,
               "participants": strings, "voice": {"resourceKey": "voice:"+occurrence, "channelId": "55"}}
        assert await es.transact(checks={"event.v2:thanks-fixture": None, "occurrence.v2:"+occurrence: None},
            writes={"event.v2:thanks-fixture": event, "occurrence.v2:"+occurrence: row})
        service = EventService(es, clock=lambda: current)
        ledger = AppreciationLedger(service, guild=1)
        presence = PresenceLedger(service)
        guild = MagicMock(spec=discord.Guild)
        guild.id, guild.unavailable = 1, False
        channel = MagicMock(spec=discord.VoiceChannel)
        channel.id, channel.guild = 55, guild
        members = {x: SimpleNamespace(id=x, guild=guild, bot=False,
            voice=SimpleNamespace(channel=channel, self_mute=True, self_deaf=True)) for x in ids}
        channel.members = list(members.values())
        channel.voice_states = {x: member.voice for x, member in members.items()}
        guild.get_channel.side_effect = lambda x: channel if x == 55 else None
        guild.get_member.side_effect = members.get
        authority = OccurrenceVoiceAuthority(guild_id=1, event_id="thanks-fixture", start_at=START,
            end_at=START+7200, channel_id=55, event_revision=1, occurrence_revision=1,
            epoch=EPOCH, allowed_members=frozenset(ids))
        observer = EventVoiceObservations(ready=lambda: True, clock=lambda: current-START)
        assert not observer.sample_presence(guild, (authority,), observed_at=current)
        for _ in range(60):
            current += 60
            for segment in observer.sample_presence(guild, (authority,), observed_at=current):
                await presence.record(**segment.ledger_fields())
        assert (await presence.read(event_id="thanks-fixture", start_at=START,
            member=str(GIVER), epoch=EPOCH))["seconds"] == 3600
        request = {"event_id": "thanks-fixture", "start_at": START, "giver": str(GIVER),
                   "epoch": EPOCH, "event_revision": 1, "occurrence_revision": 1,
                   "verified_humans": set(strings)}
        for recipient in RECIPIENTS:
            result = await ledger.accept(**request, recipient=str(recipient))
            assert result["accepted"]
            assert (await ledger.accept(**request, recipient=str(recipient)))["duplicate"]
        assert len((await ledger.pending(limit=25))["receipts"]) == 21
        assert (await skill.member_status(ctx, {"memberId": GIVER}))["totalXp"] == 0
        facade = OfflineFacade(lambda: current)
        bot = SimpleNamespace(skill_runtime=facade)
        # One lost award response commits +5 but leaves pending. Restart the
        # facade/service, preserving the actual durable rows in SQLite.
        await bridge.deliver_page(bot, guild, now=current, limit=1)
        assert facade.awards[0]["awardedXp"] == 5
        assert len((await ledger.pending(limit=25))["receipts"]) == 21
        restarted = OfflineFacade(lambda: current)
        restarted.lose_award = False
        bot.skill_runtime = restarted
        # The first replay is a duplicate; an acknowledgement response is
        # lost after commit. No additional XP and no repeated thanks.
        await bridge.deliver_page(bot, guild, now=current, limit=1)
        assert restarted.awards[0]["reason"] == "duplicate"
        assert len((await ledger.pending(limit=25))["receipts"]) == 20
        cursor = ""
        for _ in range(10):
            cursor = await bridge.deliver_page(bot, guild, now=current, after=cursor, limit=5)
            if not (await ledger.pending(limit=25))["receipts"]:
                break
        assert not (await ledger.pending(limit=25))["receipts"]
        assert sum(x["awardedXp"] for x in restarted.awards) == 95
        assert sum(x["reason"] == "capped" for x in restarted.awards) == 1
        status = await skill.member_status(ctx, {"memberId": GIVER})
        assert status["totalXp"] == status["sourceXp"]["sayThanks"] == 100
        for r in RECIPIENTS:
            assert (await skill.member_status(ctx, {"memberId": r}))["totalXp"] == 0
            assert (await ledger.stats(str(r)))["received"] == 1
        stats_ctx = SimpleNamespace(guild_id=1, actor_id=GIVER, storage=es)
        stats = await private_appreciation_stats(stats_ctx, {}, verified_human_id=GIVER)
        assert stats == {"given": 21, "received": 0, "distinctRecipients": 21, "distinctGivers": 0}
        embed = appreciation_stats_embed(stats)
        assert embed.title == "My Appreciation"
        with pytest.raises(PermissionError):
            await private_appreciation_stats(stats_ctx, {}, verified_human_id=RECIPIENTS[0])
        with pytest.raises(ValueError):
            await private_appreciation_stats(stats_ctx, {"memberId": RECIPIENTS[0]}, verified_human_id=GIVER)
        assert (await skill.member_status(context(2), {"memberId": GIVER}))["totalXp"] == 0
        assert not (await AppreciationLedger(EventService(storage(2, "event-manager")), guild=2).pending())["receipts"]
        return await snapshot()

    with TemporaryDirectory() as directory:
        source, restored = Path(directory)/"source.db", Path(directory)/"restored.db"
        with patch.object(db, "DB_PATH", source):
            db.init_db()
            expected = asyncio.run(scenario())
            with sqlite3.connect(str(source)) as src, sqlite3.connect(str(restored)) as dst:
                src.backup(dst)
        async def verify():
            assert await snapshot() == expected
            ledger = AppreciationLedger(EventService(storage(1, "event-manager")), guild=1)
            assert not (await ledger.pending(limit=25))["receipts"]
            assert (await ledger.stats(str(GIVER)))["given"] == 21
            skill, ctx = progression_factory(), context(1)
            assert (await skill.member_status(ctx, {"memberId": GIVER}))["totalXp"] == 100
            assert await snapshot() == expected
        with patch.object(db, "DB_PATH", restored):
            asyncio.run(verify())
        with patch.object(db, "DB_PATH", source):
            asyncio.run(verify())
