from types import SimpleNamespace
from unittest.mock import patch

import pytest
from skill_runtime import ManagementConflictError

from gamerhq_skill_event_manager.service import EventService
from gamerhq_skill_event_manager.skill import EventManagerSkill
from test_domain import config, timestamp
from test_service import Storage, run


def test_expiry_is_exclusive_and_a_stale_editor_cannot_reissue_an_invitation():
    async def scenario():
        now = timestamp("2030-01-06T00:00")
        storage = Storage()
        service = EventService(storage, clock=lambda: now)
        draft = {**config().to_dict(), "ownerId": "10", "invited": ["20"], "invitationTtlHours": 1}
        event = await service.create(draft)
        event_id = event["id"]
        expiry = now + 3600
        now = expiry - 1
        edit = await service.update({**event["config"], "eventId": event_id,
                                     "revision": event["revision"], "invitationTtlHours": 2})
        assert (await service.get(event_id))["invitationExpiresAt"] == {"20": expiry}
        assert (await service.pending_invitations("20"))[0]["revision"] == edit["revision"]

        now = expiry
        restarted = EventService(storage, clock=lambda: now)
        assert await restarted.pending_invitations("20") == []
        assert (await restarted.respond_to_invitation(event_id, "20", revision=edit["revision"], accept=True)) == {
            "state": "resolved", "synchronizationPending": False}
        with pytest.raises(PermissionError):
            await restarted.attendance_action(event_id, "20", "join")
        reissue = {**edit["config"], "eventId": event_id, "revision": edit["revision"], "invited": ["20"]}
        with pytest.raises(ManagementConflictError):
            await restarted.update(reissue)
        current = await restarted.get(event_id)
        assert current["invited"] == []
        assert current["members"] == ["10"]
        assert (await restarted.history(event_id))["changes"][-1]["invited"] == ["20"]
        fresh = await restarted.update({**reissue, "revision": current["revision"]})
        assert (await restarted.get(event_id))["invitationExpiresAt"] == {"20": now + 7200}
        with pytest.raises(ManagementConflictError):
            await restarted.respond_to_invitation(event_id, "20", revision=edit["revision"], accept=True)
        assert (await restarted.respond_to_invitation(event_id, "20", revision=fresh["revision"],
                                                      accept=True))["state"] == "accepted"

    run(scenario)


def test_legacy_invites_get_one_durable_grace_period_and_create_retries_keep_the_id():
    async def scenario():
        now = timestamp("2030-01-06T00:00")
        storage = Storage()
        service = EventService(storage, clock=lambda: now)
        draft = {**config().to_dict(), "ownerId": "10", "members": ["40"], "invited": ["20", "30"],
                 "requestId": "legacy-raid"}
        event = await service.create(draft)
        key = service.key(event["id"])
        legacy = storage.data[key]
        legacy.pop("invitationExpiresAt")
        legacy.pop("invitationTtlHours")
        now += 30 * 86400
        restarted = EventService(storage, clock=lambda: now)
        assert (await restarted.create(draft))["id"] == event["id"]
        with patch("gamerhq_skill_event_manager.service.time.time", return_value=now):
            await EventManagerSkill().tick(SimpleNamespace(storage=storage, resources=None), {})
        migrated = await restarted.get(event["id"])
        expiry = now + 7 * 86400
        assert migrated["invitationExpiresAt"] == {"20": expiry, "30": expiry}
        assert migrated["revision"] == legacy["revision"]
        assert migrated["members"] == ["10", "40"]
        now += 86400
        assert len(await restarted.pending_invitations("20")) == 1
        assert (await restarted.get(event["id"]))["invitationExpiresAt"] == migrated["invitationExpiresAt"]
        now = expiry
        assert await EventService(storage, clock=lambda: now).pending_invitations("30") == []

    run(scenario)


@pytest.mark.parametrize("value", [True, 0, 721, "24"])
def test_invitation_expiry_configuration_rejects_invalid_values(value):
    async def scenario():
        service = EventService(Storage(), clock=lambda: timestamp("2030-01-06T00:00"))
        with pytest.raises(ValueError, match="Invitation expiry"):
            await service.create({**config().to_dict(), "invitationTtlHours": value})

    run(scenario)


@pytest.mark.parametrize("concurrent_change", ["accept", "revoke", "expire"])
def test_acceptance_revalidates_at_commit(concurrent_change):
    async def scenario():
        now = timestamp("2030-01-06T00:00")
        storage = Storage()
        service = EventService(storage, clock=lambda: now)
        event = await service.create({**config(maxPlayers=2).to_dict(), "ownerId": "10",
                                      "invited": ["20", "30"], "invitationTtlHours": 1})
        event_id = event["id"]
        await service.materialize(event_id)
        key = service.key(event_id)
        transact = storage.transact
        validate = service.validate

        async def race_before_commit(*, checks, writes):
            if "20" in writes.get(key, {}).get("members", []):
                with patch.object(storage, "transact", new=transact):
                    if concurrent_change == "accept":
                        await service.respond_to_invitation(event_id, "30", revision=event["revision"], accept=True)
                    elif concurrent_change == "revoke":
                        await service.update({**event["config"], "eventId": event_id,
                                              "revision": event["revision"], "invited": ["30"]})
            return await transact(checks=checks, writes=writes)

        async def expire_during_validation(payload):
            nonlocal now
            result = await validate(payload)
            if concurrent_change == "expire":
                now += 3600
            return result

        with (patch.object(storage, "transact", side_effect=race_before_commit),
              patch.object(service, "validate", side_effect=expire_during_validation)):
            with pytest.raises(ManagementConflictError):
                await service.respond_to_invitation(event_id, "20", revision=event["revision"], accept=True)
        expected_members = ["10", "30"] if concurrent_change == "accept" else ["10"]
        assert (await service.get(event_id))["members"] == expected_members
        assert all(row["participants"] == expected_members for row in await service.occurrences(event_id))

    run(scenario)


def test_invitation_contract_uses_host_actor_and_guild_storage():
    async def scenario():
        skill = EventManagerSkill()
        ctx = SimpleNamespace(storage=Storage(), guild_id=1, actor_id=10)
        created = await skill.handle(ctx, "create", {**config().to_dict(), "requestId": "private",
                                                     "members": ["20"], "invitationTtlHours": 24})
        event = created["event"]
        assert event["members"] == ["10"]
        detail = await skill.handle(ctx, "get", {"eventId": event["id"]})
        assert detail["event"]["invitationTtlHours"] == 24
        assert detail["event"]["invited"] == "20"
        payload = {"eventId": event["id"], "actorId": "20", "revision": event["revision"], "accept": True}
        ctx.actor_id = 30
        assert (await skill.handle(ctx, "invite-response", payload))["state"] == "resolved"
        ctx.actor_id = None
        with pytest.raises(PermissionError):
            await skill.handle(ctx, "invite-response", payload)
        other_guild = SimpleNamespace(storage=Storage(), guild_id=2, actor_id=20)
        assert await skill.handle(other_guild, "invitations", {}) == {"invitations": []}
        with pytest.raises(ValueError, match="this tenant"):
            await skill.handle(other_guild, "invite-response", payload)
        ctx.actor_id = 20
        assert (await skill.handle(ctx, "invite-response", payload))["state"] == "accepted"
        assert (await skill.handle(ctx, "invite-response", payload))["state"] == "resolved"

    run(scenario)


def test_actorless_v1_create_replays_legacy_roster_without_granting_new_membership():
    async def scenario():
        storage = Storage()
        service = EventService(storage, clock=lambda: timestamp("2030-01-06T00:00"))
        draft = {**config().to_dict(), "requestId": "legacy-create", "ownerId": "10", "members": ["20"]}
        original = await service.create(draft)  # The 0.1.2 actorless handler used the raw draft.
        legacy = storage.data[service.key(original["id"])]
        legacy.pop("invitationExpiresAt")
        legacy.pop("invitationTtlHours")
        ctx = SimpleNamespace(storage=storage, actor_id=None)
        skill = EventManagerSkill()

        replay = (await skill.handle(ctx, "create", draft))["event"]
        assert replay["id"] == original["id"] and replay["members"] == ["10", "20"]
        with pytest.raises(ManagementConflictError):
            await skill.handle(ctx, "create", {**draft, "members": ["30"]})
        fresh = (await skill.handle(ctx, "create", {**draft, "requestId": "fresh-create"}))["event"]
        assert fresh["members"] == ["10"] and fresh["invited"] == ["20"]

    run(scenario)
