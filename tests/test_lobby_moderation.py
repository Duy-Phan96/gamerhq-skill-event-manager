"""Offline moderator contract regression coverage; no Discord/Host imports."""
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from skill_runtime import ManagementConflictError

from gamerhq_skill_event_manager import create_skill
from gamerhq_skill_event_manager.moderation import MODERATE
from gamerhq_skill_event_manager.service import EventService
from test_domain import config, timestamp
from test_service import Storage, run

NOW = timestamp("2030-01-06T00:00")


def context(storage, *, actor=20, guild=1, authorized=True):
    return SimpleNamespace(storage=storage, guild_id=guild, actor_id=actor,
                           management_authority=SimpleNamespace(allows=AsyncMock(return_value=authorized)))


async def event(service, name, *, visibility="public", official=False):
    state = await service.create({**config(name=name, visibility=visibility).to_dict(),
                                  "ownerId": "10", "invited": ["30"], "requestId": name}, official=official)
    await service.materialize(state["id"])
    return state


def request(lobby, reason="Disruptive activity"):
    return {key: lobby[key] for key in ("eventId", "startAt", "eventRevision", "occurrenceRevision")} | {"reason": reason}


def test_moderation_list_is_read_only_redacted_and_tenant_scoped():
    async def scenario():
        storage = Storage()
        service = EventService(storage, clock=lambda: NOW)
        public = await event(service, "public")
        await event(service, "private-secret", visibility="private")
        await event(service, "official", official=True)
        other = Storage()
        await event(EventService(other, clock=lambda: NOW), "foreign")
        skill = create_skill()
        ctx = context(storage)
        from copy import deepcopy
        before = deepcopy(storage.data)
        with patch("gamerhq_skill_event_manager.service.time.time", return_value=NOW):
            result = await skill.handle(ctx, "lobby-list", {})
            assert len(result["lobbies"]) == 1
            row = result["lobbies"][0]
            assert row["eventId"] == public["id"]
            assert set(row) == {"eventId", "name", "startAt", "status", "registered", "capacity",
                                "eventRevision", "occurrenceRevision"}
            assert storage.data == before
            assert (await skill.handle(context(other, guild=2), "lobby-list", {}))["lobbies"][0]["eventId"] == "foreign"
            ctx.management_authority.allows.assert_awaited_with(MODERATE, subject_id=None)
            for denied in (context(storage, authorized=False), context(storage, actor=None), context(storage, guild=0)):
                with pytest.raises(PermissionError):
                    await skill.handle(denied, "lobby-list", {})
    run(scenario)


def test_confirm_cancels_only_reviewed_occurrence_and_audits_atomically():
    async def scenario():
        storage = Storage()
        service = EventService(storage, clock=lambda: NOW)
        state = await event(service, "public")
        stored = await service.get(state["id"])
        assert "invitationExpiresAt" in stored and "invitationExpiresAt" not in state
        original = await service.occurrences(state["id"])
        skill = create_skill()
        ctx = context(storage)
        with patch("gamerhq_skill_event_manager.service.time.time", return_value=NOW):
            lobby = (await skill.handle(ctx, "lobby-list", {}))["lobbies"][0]
            proof = await skill.handle(ctx, "lobby-close-preview", request(lobby))
            payload = {"preview": proof, "confirmed": True}
            with pytest.raises(PermissionError):
                await skill.handle(context(storage, actor=21), "lobby-close-confirm", payload)
            ctx.management_authority.allows.return_value = False
            with pytest.raises(PermissionError):
                await skill.handle(ctx, "lobby-close-confirm", payload)
            ctx.management_authority.allows.return_value = True
            with pytest.raises(ValueError):
                await skill.handle(ctx, "lobby-close-confirm", {**payload, "confirmed": False})
            with pytest.raises(ManagementConflictError):
                await skill.handle(ctx, "lobby-close-confirm", {"preview": {**proof, "name": "tampered"}, "confirmed": True})
            lock = "effect.v1:" + state["id"]
            storage.data[lock] = {"pending": True}
            with pytest.raises(ManagementConflictError):
                await skill.handle(ctx, "lobby-close-confirm", payload)
            assert not any(key.startswith("moderation.v1:") for key in storage.data)
            storage.data.pop(lock)
            assert (await skill.handle(ctx, "lobby-close-confirm", payload))["state"] == "cancelled"
            assert await service.get(state["id"]) == stored
            after = await service.occurrences(state["id"])
            assert after[0]["status"] == "cancelled" and after[0]["attendance"] == []
            assert after[0]["participants"] == original[0]["participants"]
            assert after[1:] == original[1:]
            audit = await storage.get(f"moderation.v1:{original[0]['id']}:1")
            assert audit["actorId"] == "20" and audit["reason"] == "Disruptive activity"
            assert audit["action"] == "cancelled"
            assert "completionSnapshot" not in after[0]
            with pytest.raises(ValueError):
                await skill.handle(ctx, "lobby-close-confirm", payload)
            assert len([key for key in storage.data if key.startswith("moderation.v1:")]) == 1
    run(scenario)


@pytest.mark.parametrize("visibility,official", [("private", False), ("public", True)])
def test_private_and_official_events_cannot_be_moderated_by_new_contract(visibility, official):
    async def scenario():
        storage = Storage()
        service = EventService(storage, clock=lambda: NOW)
        state = await event(service, "restricted", visibility=visibility, official=official)
        row = (await service.occurrences(state["id"]))[0]
        payload = {"eventId": state["id"], "startAt": row["startAt"], "eventRevision": state["revision"],
                   "occurrenceRevision": row["revision"], "reason": "test"}
        with patch("gamerhq_skill_event_manager.service.time.time", return_value=NOW):
            with pytest.raises(ValueError, match="unavailable"):
                await create_skill().handle(context(storage), "lobby-close-preview", payload)
        assert (await service.occurrences(state["id"]))[0] == row
    run(scenario)


def test_visibility_change_after_preview_invalidates_close():
    async def scenario():
        storage = Storage()
        service = EventService(storage, clock=lambda: NOW)
        state = await event(service, "public")
        skill, ctx = create_skill(), context(storage)
        with patch("gamerhq_skill_event_manager.service.time.time", return_value=NOW):
            lobby = (await skill.handle(ctx, "lobby-list", {}))["lobbies"][0]
            proof = await skill.handle(ctx, "lobby-close-preview", request(lobby))
            await service.update({**state["config"], "visibility": "private", "eventId": state["id"], "revision": state["revision"]})
            with pytest.raises(ValueError, match="unavailable"):
                await skill.handle(ctx, "lobby-close-confirm", {"preview": proof, "confirmed": True})
        assert not any(key.startswith("moderation.v1:") for key in storage.data)
    run(scenario)
