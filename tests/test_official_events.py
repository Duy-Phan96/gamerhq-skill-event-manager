"""Official event domain foundation; no public authorization contract yet."""
import pytest
from types import SimpleNamespace
from unittest.mock import AsyncMock
from gamerhq_skill_event_manager import official_authority as auth
from skill_runtime import ManagementConflictError

from gamerhq_skill_event_manager import create_skill
from gamerhq_skill_event_manager.service import EventService
from test_domain import config, timestamp
from test_service import Storage, run


def payload(**changes):
    return {**config(kind="once", weekdays=[], startDate="2030-01-07",
                     visibility="private").to_dict(),
            "ownerId": "100", "requestId": "official-test", **changes}


def service_for(storage):
    return EventService(storage, clock=lambda: timestamp("2030-01-06T00:00"))


def test_official_classification_is_internal_and_preserves_ordinary_shape():
    async def scenario():
        service = service_for(Storage())
        ordinary = await service.create(payload(requestId="ordinary"))
        assert "official" not in ordinary
        assert "official" not in ordinary["config"]
        official = await service.create(payload(), official=True)
        assert official["official"] is True
        assert official["resourceKey"] == "event:official-test"
        assert official["config"]["visibility"] == "private"
        assert official["members"] == ["100"]
        assert official["createFingerprint"] != ordinary["createFingerprint"]
        assert (await service.create(payload(), official=True))["id"] == official["id"]
        with pytest.raises(ManagementConflictError):
            await service.create(payload())
        with pytest.raises(ManagementConflictError):
            await service.create(payload(requestId="ordinary"), official=True)
        with pytest.raises(ValueError, match="assigned organizer"):
            await service.create(payload(requestId="unowned", ownerId=None), official=True)
        with pytest.raises(ValueError, match="Unknown"):
            await service.create(payload(requestId="forged", official=True))
        assert len(await service.list()) == 2
    run(scenario)


def test_existing_management_cannot_create_or_promote_an_official_event():
    async def scenario():
        storage = Storage()
        skill = create_skill()
        ctx = SimpleNamespace(storage=storage, actor_id=100, resources=None, guild_id=1)
        with pytest.raises(PermissionError):
            await skill.handle(ctx, "create", payload(official=True))
        with pytest.raises(PermissionError):
            await skill.handle(ctx, "validate", payload(official=True))
        event = await service_for(storage).create(payload(requestId="ordinary"))
        with pytest.raises(ValueError, match="classification"):
            await skill.handle(ctx, "update", {**event["config"], "eventId": event["id"],
                                               "revision": 1, "official": True})
        assert "official" not in await service_for(storage).get(event["id"])
    run(scenario)


def test_reassign_official_is_revision_checked_and_never_admits_members():
    async def scenario():
        storage = Storage()
        service = service_for(storage)
        event = await service.create(payload(members=["200"], invited=["300"]), official=True)
        eid = event["id"]
        await service.materialize(eid)
        before = await service.get(eid)
        occurrences = await service.occurrences(eid)
        with pytest.raises(ValueError, match="already be"):
            await service.reassign_official(eid, revision=1, organizer_id="300")
        with pytest.raises(ManagementConflictError):
            await service.reassign_official(eid, revision=0, organizer_id="200")
        storage.data["effect.v1:" + eid] = {"pending": True}
        with pytest.raises(ManagementConflictError):
            await service.reassign_official(eid, revision=1, organizer_id="200")
        storage.data.pop("effect.v1:" + eid)
        after = await service.reassign_official(eid, revision=1, organizer_id="200")
        assert after["official"] is True and after["ownerId"] == "200"
        assert after["createdBy"] == "100" and after["revision"] == 2
        assert after["members"] == before["members"] and after["resourceKey"] == before["resourceKey"]
        assert after["config"] == before["config"]
        assert await service.occurrences(eid) == occurrences
        assert (await service.create(payload(members=["200"], invited=["300"]), official=True))["ownerId"] == "200"
        assert (await service.reassign_official(eid, revision=2, organizer_id="200"))["revision"] == 2
        with pytest.raises(ValueError):
            await service_for(Storage()).reassign_official(eid, revision=2, organizer_id="200")
    run(scenario)


def test_official_departure_cannot_transfer_authority_to_a_regular_participant():
    async def scenario():
        storage = Storage()
        service = service_for(storage)
        event = await service.create(payload(visibility="public", members=["200"]), official=True)
        eid = event["id"]
        await service.materialize(eid)
        before = await service.get(eid)
        with pytest.raises(ValueError, match="authorized organizer"):
            await service.attendance_action(eid, "100", "leave")
        assert await service.get(eid) == before
        await service.reassign_official(eid, revision=1, organizer_id="200")
        await service.attendance_action(eid, "100", "leave")
        assert (await service.get(eid))["ownerId"] == "200"
        await service.attendance_action(eid, "200", "leave")
        ended = await service.get(eid)
        assert ended["status"] == "deleted" and ended["official"] is True
        assert not ended.get("ownerId") and ended["members"] == []
    run(scenario)


def test_official_classification_survives_existing_editor_and_phase3_policy():
    async def scenario():
        service = service_for(Storage())
        event = await service.create(payload(participationMode="application_required",
            applicationQuestions=[{"id": "q1", "label": "Why join?", "required": True}]), official=True)
        eid = event["id"]
        edit = {key: value for key, value in event["config"].items()
                if key not in ("participationMode", "applicationQuestions")}
        changed = await service.update({**edit, "eventId": eid, "revision": 1, "name": "Community raid"})
        assert changed["official"] is True
        assert changed["config"]["participationMode"] == "application_required"
        assert changed["config"]["applicationQuestions"] == event["config"]["applicationQuestions"]
        assert changed["resourceKey"] == event["resourceKey"]
    run(scenario)


def context(storage, actor, *, organizers=(), admins=()):
    async def allows(policy, *, subject_id=None):
        if subject_id is not None:
            return actor in admins and policy == auth.ORGANIZE and subject_id in (*organizers, *admins)
        return (actor in admins or actor in organizers) if policy == auth.ORGANIZE else (
            actor in admins if policy == auth.ADMINISTER else False)
    return SimpleNamespace(storage=storage, actor_id=actor, resources=None, guild_id=1,
                           management_authority=SimpleNamespace(allows=AsyncMock(side_effect=allows)))


def test_paired_authority_official_creation_edit_and_role_revocation():
    async def scenario():
        storage = Storage()
        skill = create_skill()
        denied = context(storage, 100)
        authorized = context(storage, 100, organizers=(100,))
        assert "officialPolicy" not in await skill.handle(denied, "describe", {})
        assert (await skill.handle(authorized, "describe", {}))["officialPolicy"]["canCreate"]
        draft = payload(official=True, ownerId="999")
        with pytest.raises(PermissionError):
            await skill.handle(denied, "create", draft)
        preview = await skill.handle(authorized, "validate", draft)
        assert preview["official"] is True
        created = (await skill.handle(authorized, "create", draft))["event"]
        assert created["official"] is True and created["ownerId"] == "100"
        eid = created["id"]
        owner_state = (await skill.handle(authorized, "get", {"eventId": eid}))["state"]
        assert owner_state["canManageOfficial"] is True and owner_state["canReassignOfficial"] is False
        revoked_state = (await skill.handle(denied, "get", {"eventId": eid}))["state"]
        assert revoked_state["canManageOfficial"] is False
        system_state = (await skill.handle(SimpleNamespace(storage=storage, actor_id=None), "list", {}))["events"][0]
        assert "canManageOfficial" not in system_state and "canReassignOfficial" not in system_state
        assert "canManageOfficial" not in await service_for(storage).get(eid)
        changed = {**created["config"], "eventId": eid, "revision": 1, "name": "New name"}
        with pytest.raises(PermissionError):
            await skill.handle(denied, "update", changed)
        with pytest.raises(PermissionError):
            await skill.handle(context(storage, 200, organizers=(200,)), "set-active",
                               {"eventId": eid, "revision": 1, "active": False})
        with pytest.raises(PermissionError):
            await skill.handle(SimpleNamespace(storage=storage, actor_id=None), "delete",
                               {"eventId": eid, "revision": 1})
        result = await skill.handle(authorized, "update", changed)
        assert result["event"]["official"] is True
        with pytest.raises(ValueError, match="classification"):
            await skill.handle(authorized, "update", {**changed, "revision": 2, "official": False})
    run(scenario)


def test_official_private_scope_and_admin_assignment():
    async def scenario():
        storage = Storage()
        service = service_for(storage)
        skill = create_skill()
        event = await service.create(payload(members=["200"], invited=["300"]), official=True)
        eid = event["id"]
        outsider = context(storage, 400, organizers=(400,))
        admin = context(storage, 500, organizers=(200,), admins=(500,))
        assert (await skill.handle(outsider, "list", {}))["events"] == []
        with pytest.raises(PermissionError):
            await skill.handle(outsider, "get", {"eventId": eid})
        assert (await skill.handle(outsider, "official-mine", {}))["events"] == []
        assert (await skill.handle(admin, "official-mine", {}))["events"][0]["eventId"] == eid
        assignment = {"eventId": eid, "revision": 1, "organizerId": "200"}
        with pytest.raises(PermissionError):
            await skill.handle(outsider, "official-reassign", assignment)
        with pytest.raises(ValueError):
            await skill.handle(admin, "official-reassign", {**assignment, "organizerId": "300"})
        assert (await skill.handle(admin, "official-reassign-preview", assignment))["organizerId"] == "200"
        with pytest.raises(PermissionError):
            await skill.handle(context(storage, 500, admins=(500,)), "official-reassign", assignment)
        result = await skill.handle(admin, "official-reassign", assignment)
        assert result["event"]["ownerId"] == "200"
        with pytest.raises(ManagementConflictError):
            await skill.handle(admin, "official-reassign", assignment)
        assert (await skill.handle(context(storage, 200, organizers=(200,)), "official-mine", {}))["events"][0]["eventId"] == eid
        with pytest.raises(PermissionError):
            await skill.handle(context(storage, 100, organizers=(100,)), "delete", {"eventId": eid, "revision": 2})
    run(scenario)


def test_official_phase3_review_and_forged_attendance_manager_are_denied():
    async def scenario():
        service = service_for(Storage())
        skill = create_skill()
        event = await service.create(payload(participationMode="application_required",
            applicationQuestions=[{"id": "q1", "label": "Why join?", "required": True}]), official=True)
        eid = event["id"]
        with pytest.raises(PermissionError):
            await skill.handle(context(service.storage, 100), "application-list", {"eventId": eid})
        with pytest.raises(PermissionError):
            await skill.handle(context(service.storage, 400), "attendance-plan",
                               {"eventId": eid, "manager": True})
        result = await skill.handle(context(service.storage, 100, organizers=(100,)),
                                    "application-list", {"eventId": eid})
        assert result["applications"] == []
    run(scenario)
