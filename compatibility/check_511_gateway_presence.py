"""Private qualification only: actual installed Event Manager and Host SQLite.

Synthetic current gateway snapshots exercise the internal seam directly.
This is not a production import, registered contract or actual gateway test.
"""
import asyncio
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import discord
import pytest

from database import db
from hosts.gamerhq.event_voice_observations import EventVoiceObservations, OccurrenceVoiceAuthority
from hosts.gamerhq.skill_host import CapabilityPermissions, GamerHQSkillStorage
from gamerhq_skill_event_manager.appreciation import AppreciationLedger
from gamerhq_skill_event_manager.presence import PresenceLedger
from gamerhq_skill_event_manager.service import EventService

START = 10000
EPOCH = 9000


def gateway_fixture(guild_id, channel_id):
    guild = MagicMock(spec=discord.Guild)
    guild.id, guild.unavailable = guild_id, False
    channel = MagicMock(spec=discord.VoiceChannel)
    channel.id, channel.guild = channel_id, guild
    members = {ident: SimpleNamespace(id=ident, guild=guild, bot=False,
        voice=SimpleNamespace(channel=channel, self_mute=True, self_deaf=True))
        for ident in (11, 22)}
    channel.members = list(members.values())
    channel.voice_states = {ident: member.voice for ident, member in members.items()}
    guild.get_channel.side_effect = lambda ident: channel if ident == channel.id else None
    guild.get_member.side_effect = members.get
    return guild, channel, members


def test_split_presence_gateway_restart_generation_and_actual_sqlite():
    async def scenario():
        def store(guild):
            return GamerHQSkillStorage(guild_id=guild, skill_id="event-manager",
                permissions=CapabilityPermissions(("storage.skill", "storage.atomic")))

        current = START
        storage = store(1)
        event = {"id": "test", "status": "active", "revision": 1,
                 "members": ["11", "22"], "ownerId": "11",
                 "config": {"voiceEnabled": True, "durationMinutes": 120}}
        row_key = f"occurrence.v2:test:{START}"
        row = {"id": f"test:{START}", "startAt": START, "status": "active", "revision": 1,
               "participants": ["11", "22"],
               "voice": {"resourceKey": f"voice:test:{START}", "channelId": "55"}}
        assert await storage.transact(checks={"event.v2:test": None, row_key: None},
            writes={"event.v2:test": event, row_key: row})
        service = EventService(storage, clock=lambda: current)
        ledger = PresenceLedger(service)
        thanks = AppreciationLedger(service, guild=1)
        guild, channel, members = gateway_fixture(1, 55)
        authority = OccurrenceVoiceAuthority(guild_id=1, event_id="test", start_at=START,
            end_at=START+7200, channel_id=55, event_revision=1, occurrence_revision=1,
            epoch=EPOCH, allowed_members=frozenset((11, 22)))
        observer = EventVoiceObservations(ready=lambda: True, clock=lambda: current-START)

        async def sample(observer, authority):
            segments = observer.sample_presence(guild, (authority,), observed_at=current)
            for segment in segments:
                fields = segment.ledger_fields()
                result = await ledger.record(**fields)
                assert await ledger.record(**fields) == result  # retry is exactly idempotent
            return segments

        assert not await sample(observer, authority)
        for _ in range(35):
            current += 60
            assert len(await sample(observer, authority)) == 2
        assert await ledger.read(event_id="test", start_at=START, member="11", epoch=EPOCH) == {
            "seconds": 2100, "hostedSeconds": 2100}

        # Five minutes of unobserved time; new gateway process and voice
        # channel generation, same occurrence and stored intervals.
        current += 300
        restarted_row = {**row, "revision": 2,
                         "voice": {**row["voice"], "channelId": "66"}}
        assert await storage.transact(checks={row_key: row}, writes={row_key: restarted_row})
        guild, channel, members = gateway_fixture(1, 66)
        authority = replace(authority, channel_id=66, occurrence_revision=2)
        storage = store(1)
        service = EventService(storage, clock=lambda: current)
        ledger = PresenceLedger(service)
        thanks = AppreciationLedger(service, guild=1)
        observer = EventVoiceObservations(ready=lambda: True, clock=lambda: current-START)
        assert not await sample(observer, authority)
        for _ in range(24):
            current += 60
            assert len(await sample(observer, authority)) == 2
        assert (await ledger.read(event_id="test", start_at=START, member="11", epoch=EPOCH))["seconds"] == 3540
        request = {"event_id": "test", "start_at": START, "giver": "11", "recipient": "22",
                   "epoch": EPOCH, "event_revision": 1, "occurrence_revision": 2,
                   "verified_humans": {"11", "22"}}
        with pytest.raises(PermissionError):
            await thanks.accept(**request)
        current += 60
        assert len(await sample(observer, authority)) == 2
        assert await ledger.read(event_id="test", start_at=START, member="11", epoch=EPOCH) == {
            "seconds": 3600, "hostedSeconds": 3600}
        accepted = await thanks.accept(**request)
        assert accepted["accepted"] is True
        assert (await thanks.accept(**request))["duplicate"] is True
        assert await thanks.stats("11") == {
            "given": 1, "received": 0, "distinctRecipients": 1, "distinctGivers": 0}
        assert await thanks.stats("22") == {
            "given": 0, "received": 1, "distinctRecipients": 0, "distinctGivers": 1}
        assert len((await thanks.pending())["receipts"]) == 1

        # No cross-tenant read or receipt, even with the same member/event IDs.
        other_service = EventService(store(2), clock=lambda: current)
        assert (await PresenceLedger(other_service).read(event_id="test", start_at=START,
            member="11", epoch=EPOCH))["seconds"] == 0
        other = AppreciationLedger(other_service, guild=2)
        assert (await other.stats("11"))["given"] == 0
        assert not (await other.pending())["receipts"]

    with TemporaryDirectory() as directory, patch.object(db, "DB_PATH", Path(directory) / "state.db"):
        db.init_db()
        asyncio.run(scenario())
