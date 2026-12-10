import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from skill_runtime import ManagementConflictError

from gamerhq_skill_event_manager import create_skill
from gamerhq_skill_event_manager.applications import ApplicationService
from gamerhq_skill_event_manager.service import EventService
from test_domain import config, timestamp
from test_service import Storage, run

NOW = timestamp("2030-01-01T00:00")
QUESTIONS = [{"id": "rank", "label": "What is your current rank?", "required": True}]


async def setup(*, capacity=3, visibility="public", invited=(), questions=QUESTIONS, storage=None, ttl=168):
    service = EventService(storage if storage is not None else Storage(), clock=lambda: NOW)
    event = await service.create({**config(kind="once", weekdays=[], visibility=visibility,
        maxPlayers=capacity, participationMode="application_required", applicationQuestions=questions).to_dict(),
        "ownerId": "10", "invited": list(invited), "invitationTtlHours": ttl, "requestId": "application-event"})
    await service.materialize(event["id"])
    return service, ApplicationService(service), event["id"]


async def submit(apps, event_id, actor="20", request="request-1", answers=None):
    event = await apps.events.get(event_id)
    return await apps.submit(event_id, actor, event_revision=event["revision"],
                             request_id=request, answers={"rank": "Gold"} if answers is None else answers)


async def review(apps, event_id, actor="20", *, accept=True, host="10"):
    event = await apps.events.get(event_id)
    app = await apps.get(event_id, actor)
    return await apps.review(event_id, host, member_id=actor, event_revision=event["revision"],
                             revision=app["revision"], accept=accept)


def test_default_config_and_recurring_semantics_unchanged():
    assert "participationMode" not in config().to_dict()
    assert "applicationQuestions" not in config().to_dict()
    with pytest.raises(ValueError):
        config(participationMode="application_required")
    with pytest.raises(ValueError):
        config(applicationQuestions=QUESTIONS)


@pytest.mark.parametrize("questions", [
    QUESTIONS * 2,
    [{"id": "x", "label": "x" * 46}],
    [{"id": "x", "label": "x", "required": "true"}],
    [{"id": "x x", "label": "x"}],
    [{"id": str(i), "label": "x"} for i in range(6)],
])
def test_invalid_questions(questions):
    with pytest.raises(ValueError):
        config(kind="once", weekdays=[], participationMode="application_required", applicationQuestions=questions)


def test_direct_join_legacy_shape_and_flow():
    async def scenario():
        service = EventService(Storage(), clock=lambda: NOW)
        event = await service.create({**config(kind="once", weekdays=[], visibility="public").to_dict(),
                                      "ownerId": "10"})
        assert await service.attendance_action(event["id"], "20", "join") == "You joined the next session."
        assert "20" in (await service.occurrences(event["id"]))[0]["participants"]
        assert "participationMode" not in (await service.get(event["id"]))["config"]
    run(scenario)


def test_preview_validation_duplicate_and_private_answers():
    async def scenario():
        service, apps, event_id = await setup()
        preview = await apps.preview(event_id, "20")
        assert preview["questions"] == QUESTIONS
        with pytest.raises(ValueError):
            await submit(apps, event_id, answers={})
        with pytest.raises(ValueError):
            await submit(apps, event_id, answers={"rank": "x" * 501})
        app = await submit(apps, event_id)
        assert app["status"] == "pending"
        assert await submit(apps, event_id) == app
        with pytest.raises(ManagementConflictError):
            await submit(apps, event_id, request="another")
        with pytest.raises(ManagementConflictError):
            await submit(apps, event_id, answers={"rank": "Silver"})
        assert "Gold" not in repr(await service.get(event_id))
        assert "Gold" not in repr(await service.history(event_id))
        with pytest.raises(PermissionError):
            await apps.list(event_id, "30")
        with pytest.raises(ValueError):
            await apps.get(event_id, "30")
        assert (await apps.list(event_id, "10"))["applications"][0]["answers"] == {"rank": "Gold"}
        assert "answers" not in (await apps.mine("20"))[0]
    run(scenario)


def test_optional_questions_and_atomic_acceptance_restart():
    async def scenario():
        service, apps, event_id = await setup(questions=[{"id": "x", "label": "Role", "required": False}])
        app = await submit(apps, event_id, answers={})
        before = await service.get(event_id)
        with pytest.raises(PermissionError):
            await service.attendance_action(event_id, "20", "join")
        with pytest.raises(PermissionError):
            await review(apps, event_id, host="30")
        result = await review(apps, event_id)
        assert result["status"] == "accepted" and result["synchronizationPending"]
        assert (await apps.get(event_id, "20"))["answers"] == {}
        after = await service.get(event_id)
        assert after["members"] == ["10", "20"]
        assert after["resourceKey"] == before["resourceKey"]
        assert (await service.occurrences(event_id))[0]["participants"] == ["10", "20"]
        restarted = ApplicationService(EventService(service.storage, clock=lambda: NOW))
        retry = await restarted.review(event_id, "10", member_id="20", event_revision=before["revision"],
                                       revision=app["revision"], accept=True)
        assert retry["status"] == "accepted"
        assert (await restarted.events.get(event_id))["members"] == ["10", "20"]
        assert (await restarted.get(event_id, "20"))["status"] == "accepted"
    run(scenario)


def test_decline_withdraw_and_tenant_isolation():
    async def scenario():
        service, apps, event_id = await setup()
        await submit(apps, event_id, "20")
        await submit(apps, event_id, "30")
        assert (await review(apps, event_id, accept=False))["status"] == "declined"
        assert (await apps.withdraw(event_id, "30", revision=1))["status"] == "withdrawn"
        assert (await apps.withdraw(event_id, "30", revision=1))["status"] == "withdrawn"
        assert (await service.get(event_id))["members"] == ["10"]
        with pytest.raises(ValueError):
            await submit(apps, event_id, "20", request="fresh")
        assert (await submit(apps, event_id, "30", request="fresh"))["status"] == "pending"
        assert (await submit(apps, event_id, "30"))["status"] == "pending"
        other = ApplicationService(EventService(Storage(), clock=lambda: NOW))
        assert await other.mine("20") == []
        with pytest.raises(ValueError):
            await other.get(event_id, "20")
    run(scenario)


def test_private_invitation_cannot_bypass_application_and_approval():
    async def scenario():
        service, apps, event_id = await setup(visibility="private", invited=("20",))
        with pytest.raises(PermissionError):
            await submit(apps, event_id, "30")
        with pytest.raises(ValueError):
            await service.respond_to_invitation(event_id, "20", revision=1, accept=True)
        await submit(apps, event_id)
        row = (await service.occurrences(event_id))[0]
        with pytest.raises(PermissionError):
            await service.participate(event_id, row["startAt"], ["10", "20"], revision=row["revision"])
        assert (await review(apps, event_id))["status"] == "accepted"
        assert (await service.get(event_id))["invited"] == []
    run(scenario)


class RacingStorage(Storage):
    """Force two approvals to read the same revision before either CAS."""
    def __init__(self):
        super().__init__()
        self.arrivals = 0
        self.ready = asyncio.Event()

    async def transact(self, *, checks, writes):
        if any(key.startswith("application.v1:") and value and value.get("status") == "accepted"
               for key, value in writes.items()):
            self.arrivals += 1
            if self.arrivals == 2:
                self.ready.set()
            await asyncio.wait_for(self.ready.wait(), timeout=2)
        return await super().transact(checks=checks, writes=writes)


def test_parallel_approvals_do_not_overbook():
    async def scenario():
        storage = RacingStorage()
        service, apps, event_id = await setup(capacity=2, storage=storage)
        await submit(apps, event_id, "20")
        await submit(apps, event_id, "30")
        results = await asyncio.gather(*[
            apps.review(event_id, "10", member_id=actor, event_revision=1, revision=1, accept=True)
            for actor in ("20", "30")], return_exceptions=True)
        assert storage.arrivals == 2
        assert sum(isinstance(result, dict) and result["status"] == "accepted" for result in results) == 1
        assert sum(isinstance(result, ManagementConflictError) for result in results) == 1
        assert len((await service.get(event_id))["members"]) == 2
        assert len((await service.occurrences(event_id))[0]["participants"]) == 2
        pending = "20" if (await apps.get(event_id, "20"))["status"] == "pending" else "30"
        with pytest.raises(ValueError, match="full"):
            await review(apps, event_id, pending)
    run(scenario)


def test_edit_stale_delete_host_transfer():
    async def scenario():
        service, apps, event_id = await setup()
        await submit(apps, event_id)
        before = await service.get(event_id)
        await service.update({**before["config"], "eventId": event_id, "revision": before["revision"], "name": "Changed"})
        assert (await apps.get(event_id, "20"))["status"] == "withdrawn"
        await apps.close_stale(event_id)
        await submit(apps, event_id, request="new")
        await review(apps, event_id)
        await submit(apps, event_id, "30")
        event = await service.get(event_id)
        await service.leave_event(event, "10", revision=event["revision"])
        with pytest.raises(PermissionError):
            await apps.list(event_id, "10")
        assert (await apps.list(event_id, "20"))["applications"]
        event = await service.get(event_id)
        await service.set_status(event_id, event["revision"], "deleted")
        await apps.close_stale(event_id)
        assert (await apps.get(event_id, "30"))["status"] == "withdrawn"
        with pytest.raises(ValueError):
            await submit(apps, event_id, "30", request="after-delete")
    run(scenario)


def test_effect_claim_blocks_acceptance_without_partial_commit_and_retries():
    async def scenario():
        service, apps, event_id = await setup()
        await submit(apps, event_id)
        lock = "effect.v1:" + event_id
        service.storage.data[lock] = {"token": "synthetic"}
        with pytest.raises(ManagementConflictError):
            await review(apps, event_id)
        assert (await apps.get(event_id, "20"))["status"] == "pending"
        assert (await service.get(event_id))["members"] == ["10"]
        del service.storage.data[lock]
        assert (await review(apps, event_id))["status"] == "accepted"
        assert (await service.occurrences(event_id))[0]["participants"].count("20") == 1
    run(scenario)


def test_management_actor_is_not_supplied_by_payload():
    async def scenario():
        service, apps, event_id = await setup()
        await submit(apps, event_id)
        skill = create_skill()
        handlers = {}
        await skill.register(SimpleNamespace(management=SimpleNamespace(expose=lambda name, handler: handlers.update({name: handler})),
            scheduler=SimpleNamespace(register_handler=lambda *a: None)))
        handler = handlers["event-manager.application-list.v1"]
        assert (await handler(SimpleNamespace(storage=service.storage, actor_id=None), {"eventId": event_id, "actorId": "10"}))["code"] == "forbidden"
        assert (await handler(SimpleNamespace(storage=service.storage, actor_id=30), {"eventId": event_id, "actorId": "10"}))["code"] == "forbidden"
    run(scenario)


def test_private_expiry_revoke_and_no_existence_disclosure():
    async def scenario():
        service, apps, event_id = await setup(visibility="private", invited=("20",), ttl=1)
        await submit(apps, event_id)
        with pytest.raises(PermissionError, match="This event is unavailable"):
            await apps.preview(event_id, "30")
        with pytest.raises(PermissionError, match="This event is unavailable"):
            await apps.preview("unknown-event", "30")
        with pytest.raises(ValueError, match="No application found"):
            await apps.get(event_id, "30")
        with pytest.raises(ValueError, match="No application found"):
            await apps.get("unknown-event", "30")
        service.clock = lambda: NOW + 3600
        assert (await apps.get(event_id, "20"))["status"] == "withdrawn"
        assert (await apps.get(event_id, "20"))["answers"] == {}
        with pytest.raises(ValueError):
            await review(apps, event_id)
        await apps.close_stale(event_id)
        saved = await service.storage.get(apps.key(event_id, "20"))
        assert saved["status"] == "withdrawn" and saved["answers"] == {}
        assert saved["requests"] == {"request-1": None}
        assert (await service.get(event_id))["members"] == ["10"]
    run(scenario)


def test_cancelled_session_closes_pending_and_cannot_accept():
    async def scenario():
        service, apps, event_id = await setup()
        await submit(apps, event_id)
        row = (await service.occurrences(event_id))[0]
        await service.transition(event_id, row["startAt"], "cancelled", revision=row["revision"])
        assert (await apps.get(event_id, "20"))["status"] == "withdrawn"
        with pytest.raises(ValueError):
            await review(apps, event_id)
        await apps.close_stale(event_id)
        assert (await service.storage.get(apps.key(event_id, "20")))["answers"] == {}
    run(scenario)


def test_answer_minimization_after_all_terminal_decisions():
    async def scenario():
        service, apps, event_id = await setup(capacity=4)
        for actor in ("20", "30", "40"):
            await submit(apps, event_id, actor, answers={"rank": "private-" + actor})
        await review(apps, event_id, "20")
        await review(apps, event_id, "30", accept=False)
        await apps.withdraw(event_id, "40", revision=1)
        for actor in ("20", "30", "40"):
            stored = await service.storage.get(apps.key(event_id, actor))
            assert stored["answers"] == {} and stored["questions"] == []
            assert stored["requests"] == {"request-1": None}
            assert "private-" + actor not in repr(stored)
        assert "private-" not in repr(await service.history(event_id))
    run(scenario)


def test_old_editor_preserves_mode_and_direct_toggle_invalidates_pending():
    async def scenario():
        service, apps, event_id = await setup()
        await submit(apps, event_id)
        before = await service.get(event_id)
        old_payload = {key: value for key, value in before["config"].items()
                       if key not in ("participationMode", "applicationQuestions")}
        await service.update({**old_payload, "eventId": event_id, "revision": before["revision"], "maxPlayers": 4})
        current = await service.get(event_id)
        assert current["config"]["participationMode"] == "application_required"
        assert current["config"]["applicationQuestions"] == QUESTIONS
        assert (await apps.get(event_id, "20"))["status"] == "pending"
        await service.update({**old_payload, "eventId": event_id, "revision": current["revision"],
                              "participationMode": "direct_join"})
        assert (await apps.get(event_id, "20"))["status"] == "withdrawn"
        assert "participationMode" not in (await service.get(event_id))["config"]
        assert await service.attendance_action(event_id, "20", "join") == "You joined the next session."
        assert (await service.get(event_id))["resourceKey"] == before["resourceKey"]
    run(scenario)


def test_failed_discord_sync_keeps_acceptance_and_reuses_identity():
    async def scenario():
        service, apps, event_id = await setup()
        await submit(apps, event_id)
        resources = SimpleNamespace(ensure_area=AsyncMock(return_value={"channelId": "100", "messageId": "200"}))
        await service.reconcile(event_id, resources)
        assert resources.ensure_area.await_args.kwargs["member_ids"] == (10,)
        assert "Gold" not in resources.ensure_area.await_args.kwargs["overview"]
        await review(apps, event_id)
        resources.ensure_area.side_effect = RuntimeError("synthetic delivery error")
        with pytest.raises(RuntimeError):
            await service.reconcile(event_id, resources)
        assert (await apps.get(event_id, "20"))["status"] == "accepted"
        assert await service.storage.get("effect.v1:" + event_id) is None
        restarted = EventService(service.storage, clock=lambda: NOW)
        resources.ensure_area.side_effect = None
        await restarted.reconcile(event_id, resources)
        await restarted.reconcile(event_id, resources)
        calls = resources.ensure_area.await_args_list
        assert {call.kwargs["key"] for call in calls} == {"event:" + event_id}
        assert all(call.kwargs["member_ids"] == (10, 20) for call in calls[1:])
        assert (await restarted.get(event_id))["chat"] == {"channelId": "100", "messageId": "200"}
        assert (await restarted.occurrences(event_id))[0]["participants"].count("20") == 1
    run(scenario)


def test_empty_question_form_and_late_stale_confirm():
    async def scenario():
        service, apps, event_id = await setup(questions=[])
        preview = await apps.preview(event_id, "20", answers={})
        assert preview["questions"] == [] and preview["answers"] == {}
        event = await service.get(event_id)
        await service.set_status(event_id, event["revision"], "paused")
        with pytest.raises(ManagementConflictError):
            await apps.submit(event_id, "20", event_revision=preview["eventRevision"], request_id="old", answers={})
        event = await service.get(event_id)
        await service.set_status(event_id, event["revision"], "active")
        assert (await submit(apps, event_id, answers={}))["status"] == "pending"
    run(scenario)


def test_existing_builder_contract_roundtrip_no_second_event_or_resource():
    """Follow the exact existing editor's describe/validate/create/get/update shape."""
    from unittest.mock import patch
    async def scenario():
        storage = Storage()
        resources = SimpleNamespace(ensure_area=AsyncMock(return_value={"channelId": "100", "messageId": "200"}))
        ctx = SimpleNamespace(storage=storage, actor_id=10, guild_id=1, resources=resources)
        skill = create_skill()
        with patch("gamerhq_skill_event_manager.service.time.time", return_value=NOW):
            described = await skill.handle(ctx, "describe", {})
            assert "participationMode" not in described["defaultDraft"]
            policy = described["participationPolicy"]
            assert policy["default"] == "direct_join" and policy["maxQuestions"] == 5
            draft = {**described["defaultDraft"], "name": "Raid", "startDate": "2030-01-02",
                     "visibility": "public", "members": "10", "invited": "20",
                     "participationMode": "application_required", "applicationQuestions": QUESTIONS}
            payload = {**draft, "requestId": "builder-request", "ownerId": "10"}
            preview = await skill.handle(ctx, "validate", payload)
            assert preview["config"]["applicationQuestions"] == QUESTIONS
            assert storage.data == {}
            created = await skill.handle(ctx, "create", payload)
            event_id = created["event"]["id"]
            assert event_id == "builder-request"
            await skill.handle(ctx, "reconcile", {"eventId": event_id})
            retry = await skill.handle(ctx, "create", payload)
            assert retry["event"]["id"] == event_id
            current = (await skill.handle(ctx, "get", {"eventId": event_id}))["event"]
            assert current["applicationQuestions"] == QUESTIONS
            edit = {key: value for key, value in current.items() if key not in ("id", "revision")}
            edit.update(eventId=event_id, revision=current["revision"], description="Updated details")
            await skill.handle(ctx, "validate", edit)
            await skill.handle(ctx, "update", edit)
            await skill.handle(ctx, "reconcile", {"eventId": event_id})
            assert list(await storage.list_keys(prefix="event.v2:")) == ["event.v2:" + event_id]
            assert len(await storage.list_keys(prefix="occurrence.v2:")) == 1
            assert {call.kwargs["key"] for call in resources.ensure_area.await_args_list} == {"event:" + event_id}
            state = (await skill.handle(ctx, "get", {"eventId": event_id}))["state"]
            assert state["chat"] == {"channelId": "100", "messageId": "200"}
            assert state["config"]["description"] == "Updated details"
            assert state["members"] == ["10"]
            assert state["invited"] == ["20"]
            ctx.actor_id = 20
            invites = await skill.handle(ctx, "invitations", {})
            assert invites["invitations"][0]["participationMode"] == "application_required"
            preview = await skill.handle(ctx, "application-preview", {"eventId": event_id})
            await skill.handle(ctx, "application-submit", {"eventId": event_id,
                "eventRevision": preview["eventRevision"], "requestId": "apply-20", "answers": {"rank": "Gold"}})
            assert (await skill.handle(ctx, "my-events", {}))["events"] == []
            assert (await skill.handle(ctx, "application-mine", {}))["applications"][0]["status"] == "pending"
            ctx.actor_id = 10
            listing = await skill.handle(ctx, "application-list", {"eventId": event_id})
            await skill.handle(ctx, "application-review", {"eventId": event_id, "memberId": "20",
                "eventRevision": listing["eventRevision"], "revision": listing["applications"][0]["revision"], "accept": True})
            ctx.actor_id = 20
            assert (await skill.handle(ctx, "my-events", {}))["events"] == [{"eventId": event_id, "name": "Raid"}]
            assert len(await storage.list_keys(prefix="event.v2:")) == 1
            assert len(await storage.list_keys(prefix="occurrence.v2:")) == 1
            assert len(await storage.list_keys(prefix="application.v1:")) == 1
    run(scenario)


def test_enable_mode_preserves_existing_direct_join_participants_and_invite_shape():
    async def scenario():
        service = EventService(Storage(), clock=lambda: NOW)
        event = await service.create({**config(kind="once", weekdays=[], visibility="public").to_dict(),
                                      "ownerId": "10", "invited": ["30"]})
        assert await service.pending_invitations("30") == [{"eventId": event["id"], "name": "Raid", "revision": 1}]
        await service.attendance_action(event["id"], "20", "join")
        before = await service.get(event["id"])
        rows = await service.occurrences(event["id"])
        payload = {**before["config"], "eventId": event["id"], "revision": before["revision"],
                   "participationMode": "application_required"}
        await service.validate(payload)
        result = await service.update(payload)
        assert result["resourceKey"] == before["resourceKey"]
        assert result["members"] == before["members"]
        assert (await service.occurrences(event["id"]))[0]["id"] == rows[0]["id"]
        assert (await service.occurrences(event["id"]))[0]["participants"] == rows[0]["participants"]
        assert await service.attendance_action(event["id"], "20", "join") == "You're already registered for this session."
        with pytest.raises(PermissionError, match="Apply"):
            await service.attendance_action(event["id"], "40", "join")
    run(scenario)


def test_builder_preview_rejects_unsupported_policy_before_save():
    async def scenario():
        service = EventService(Storage(), clock=lambda: NOW)
        draft = {**config(kind="once", weekdays=[], visibility="public").to_dict(),
                 "participationMode": "application_required"}
        with pytest.raises(ValueError, match="require a host"):
            await service.validate(draft)
        with pytest.raises(ValueError, match="must apply"):
            await service.validate({**draft, "ownerId": "10", "members": ["20"]})
        assert service.storage.data == {}
        event = await service.create({**config(kind="once", weekdays=[], visibility="public").to_dict(), "ownerId": "10"})
        service.clock = lambda: timestamp("2030-01-01T19:01")
        payload = {**event["config"], "eventId": event["id"], "revision": event["revision"],
                   "participationMode": "application_required"}
        with pytest.raises(ValueError, match="future one-time"):
            await service.validate(payload)
        with pytest.raises(ValueError, match="future one-time"):
            await service.update(payload)
        assert "participationMode" not in (await service.get(event["id"]))["config"]
    run(scenario)


def test_existing_occurrence_editor_preview_cannot_bypass_application():
    from unittest.mock import patch
    async def scenario():
        service, apps, event_id = await setup()
        skill = create_skill()
        ctx = SimpleNamespace(storage=service.storage, actor_id=10)
        row = (await service.occurrences(event_id))[0]
        payload = {"occurrenceId": row["id"], "revision": row["revision"], "participants": "10,20"}
        with patch("gamerhq_skill_event_manager.service.time.time", return_value=NOW):
            for op in ("occurrences-validate", "occurrences-update"):
                with pytest.raises(PermissionError, match="Apply"):
                    await skill.handle(ctx, op, payload)
        assert (await service.occurrences(event_id))[0]["participants"] == ["10"]
    run(scenario)


@pytest.mark.parametrize("revision", [1, 0, None, 999])
def test_private_submission_revision_cannot_reveal_event_existence(revision):
    async def scenario():
        service, apps, event_id = await setup(visibility="private", invited=("20",))
        for target in (event_id, "missing-event"):
            with pytest.raises(PermissionError, match="This event is unavailable"):
                await apps.submit(target, "30", event_revision=revision, request_id="attempt", answers={})
        assert await apps.mine("30") == []
    run(scenario)


def test_application_history_does_not_disclose_later_private_event_title():
    async def scenario():
        service, apps, event_id = await setup()
        await submit(apps, event_id)
        event = await service.get(event_id)
        await service.update({**event["config"], "eventId": event_id, "revision": event["revision"],
                              "visibility": "private", "name": "Private replacement title"})
        summary = (await apps.mine("20"))[0]
        assert summary["name"] == "Raid" and summary["status"] == "withdrawn"
        assert "Private replacement title" not in repr(summary)
        await apps.close_stale(event_id)
        assert (await apps.mine("20"))[0]["name"] == "Raid"
        assert (await apps.get(event_id, "20"))["answers"] == {}
    run(scenario)


def test_revoked_then_reissued_invitation_same_second_is_new_grant():
    async def scenario():
        service, apps, event_id = await setup(visibility="private", invited=("20", "30"))
        await submit(apps, event_id, "20")
        await submit(apps, event_id, "30")
        event = await service.get(event_id)
        deadline = event["invitationExpiresAt"]["20"]
        first_generation = event["applicationInviteGenerations"]["20"]
        await service.update({**event["config"], "eventId": event_id, "revision": event["revision"], "invited": ["30"]})
        event = await service.get(event_id)
        await service.update({**event["config"], "eventId": event_id, "revision": event["revision"], "invited": ["20", "30"]})
        event = await service.get(event_id)
        assert event["invitationExpiresAt"]["20"] == deadline
        assert event["applicationInviteGenerations"]["20"] != first_generation
        assert "applicationInviteGenerations" not in service.present(event)
        assert (await apps.get(event_id, "20"))["status"] == "withdrawn"
        assert (await apps.get(event_id, "30"))["status"] == "pending"
        with pytest.raises(ValueError, match="no longer pending"):
            await review(apps, event_id, "20")
        assert (await submit(apps, event_id, "20", request="new-grant"))["status"] == "pending"
        assert (await review(apps, event_id, "20"))["status"] == "accepted"
        assert (await apps.get(event_id, "30"))["status"] == "pending"
        assert (await service.get(event_id))["members"] == ["10", "20"]
    run(scenario)


def test_superseded_submission_cannot_return_new_attempt_answers():
    async def scenario():
        service, apps, event_id = await setup()
        await submit(apps, event_id)
        await apps.withdraw(event_id, "20", revision=1)
        await submit(apps, event_id, request="new-request", answers={"rank": "Private new answer"})
        old = await submit(apps, event_id)
        assert old["requestSuperseded"] is True and old["status"] == "pending"
        assert "answers" not in old and "questions" not in old
        assert (await apps.get(event_id, "20"))["answers"] == {"rank": "Private new answer"}
    run(scenario)


@pytest.mark.parametrize("race", ["withdraw", "cancel", "host-transfer"])
def test_owner_review_list_rejects_changed_private_snapshot(race):
    async def scenario():
        service, apps, event_id = await setup(capacity=4)
        if race == "host-transfer":
            await submit(apps, event_id, "30")
            await review(apps, event_id, "30")
        await submit(apps, event_id, "20")
        original = service.storage.transact
        fired = False

        async def change_before_check(*, checks, writes):
            nonlocal fired
            if not writes and not fired:
                fired = True
                if race == "withdraw":
                    await apps.withdraw(event_id, "20", revision=1)
                elif race == "cancel":
                    row = (await service.occurrences(event_id))[0]
                    await service.transition(event_id, row["startAt"], "cancelled", revision=row["revision"])
                else:
                    await service.leave_event(await service.get(event_id), "10")
            return await original(checks=checks, writes=writes)

        service.storage.transact = change_before_check
        with pytest.raises(ManagementConflictError):
            await apps.list(event_id, "10")
        assert fired
        if race == "host-transfer":
            with pytest.raises(PermissionError):
                await apps.list(event_id, "10")
            assert (await apps.list(event_id, "30"))["applications"]
        else:
            assert all(app["answers"] == {} for app in (await apps.list(event_id, "10"))["applications"])
    run(scenario)


def test_preview_does_not_return_private_questions_after_invitation_revoked():
    async def scenario():
        service, apps, event_id = await setup(visibility="private", invited=("20",))
        original = service.storage.transact
        fired = False

        async def revoke_before_check(*, checks, writes):
            nonlocal fired
            if not writes and not fired:
                fired = True
                event = await service.get(event_id)
                await service.update({**event["config"], "eventId": event_id, "revision": event["revision"], "invited": []})
            return await original(checks=checks, writes=writes)

        service.storage.transact = revoke_before_check
        with pytest.raises(ManagementConflictError):
            await apps.preview(event_id, "20")
        assert fired
        with pytest.raises(PermissionError):
            await apps.preview(event_id, "20")
    run(scenario)


@pytest.mark.parametrize("accept", [True, False])
def test_decision_notification_claim_result_and_review_retry(accept):
    async def scenario():
        service, apps, event_id = await setup()
        app = await submit(apps, event_id)
        event = await service.get(event_id)
        result = await review(apps, event_id, accept=accept)
        assert result["notificationState"] == "pending" and result["notificationPending"] is True
        with pytest.raises(PermissionError):
            await apps.claim_notification(event_id, "20", member_id="20", revision=result["revision"])
        claim = await apps.claim_notification(event_id, "10", member_id="20", revision=result["revision"])
        assert claim["sendAuthorized"] is True and claim["memberId"] == "20"
        assert set(claim) == {"notificationState", "sendAuthorized", "eventId", "memberId", "revision", "attemptId", "expiresAt"}
        assert "Gold" not in repr(claim)
        assert (await apps.get(event_id, "20"))["notificationState"] == "claimed"
        assert "attemptId" not in repr(await apps.list(event_id, "10"))
        assert "notificationAttempt" not in repr(await apps.get(event_id, "20"))
        restarted = ApplicationService(EventService(service.storage, clock=lambda: NOW))
        assert await restarted.claim_notification(event_id, "10", member_id="20", revision=result["revision"]) == {
            "notificationState": "claimed", "sendAuthorized": False}
        kwargs = dict(member_id="20", revision=result["revision"], attempt_id=claim["attemptId"], delivered=True)
        with pytest.raises(PermissionError):
            await restarted.finish_notification(event_id, "20", **kwargs)
        assert await restarted.finish_notification(event_id, "10", **kwargs) == {"notificationState": "delivered"}
        assert await restarted.finish_notification(event_id, "10", **kwargs) == {"notificationState": "delivered"}
        with pytest.raises(ManagementConflictError):
            await restarted.finish_notification(event_id, "10", **{**kwargs, "delivered": False})
        assert await restarted.claim_notification(event_id, "10", member_id="20", revision=result["revision"]) == {
            "notificationState": "delivered", "sendAuthorized": False}
        retried = await restarted.review(event_id, "10", member_id="20", event_revision=event["revision"],
                                         revision=app["revision"], accept=accept)
        assert retried["notificationState"] == "delivered" and retried["notificationPending"] is False
        assert retried["revision"] == result["revision"]
        assert (await service.get(event_id))["members"] == (["10", "20"] if accept else ["10"])
    run(scenario)


def test_lost_notification_claim_or_send_response_does_not_repeat_dm():
    async def scenario():
        service, apps, event_id = await setup()
        await submit(apps, event_id)
        decision = await review(apps, event_id)
        claim = await apps.claim_notification(event_id, "10", member_id="20", revision=decision["revision"])
        service.clock = lambda: claim["expiresAt"]
        restarted = ApplicationService(service)
        summary = (await restarted.mine("20"))[0]
        assert summary["status"] == "accepted"
        assert summary["notificationState"] == "unconfirmed" and not summary["notificationPending"]
        assert await restarted.claim_notification(event_id, "10", member_id="20", revision=decision["revision"]) == {
            "notificationState": "unconfirmed", "sendAuthorized": False}
        assert await restarted.finish_notification(event_id, "10", member_id="20",
            revision=decision["revision"], attempt_id=claim["attemptId"], delivered=True) == {"notificationState": "delivered"}
        assert (await service.occurrences(event_id))[0]["participants"].count("20") == 1
        assert len(await service.storage.list_keys(prefix="application.v1:")) == 1
    run(scenario)


def test_unconfirmed_notification_never_prevents_private_status_or_reconciliation():
    async def scenario():
        service, apps, event_id = await setup(visibility="private", invited=("20",))
        await submit(apps, event_id)
        decision = await review(apps, event_id)
        claim = await apps.claim_notification(event_id, "10", member_id="20", revision=decision["revision"])
        assert await apps.finish_notification(event_id, "10", member_id="20", revision=decision["revision"],
            attempt_id=claim["attemptId"], delivered=False) == {"notificationState": "unconfirmed"}
        assert (await apps.get(event_id, "20"))["status"] == "accepted"
        resources = SimpleNamespace(ensure_area=AsyncMock(return_value={"channelId": "100", "messageId": "200"}))
        await service.reconcile(event_id, resources)
        assert resources.ensure_area.await_args.kwargs["member_ids"] == (10, 20)
        assert await apps.claim_notification(event_id, "10", member_id="20", revision=decision["revision"]) == {
            "notificationState": "unconfirmed", "sendAuthorized": False}
    run(scenario)


def test_notification_claim_rejects_pending_and_stale_callbacks_after_reapply():
    async def scenario():
        service, apps, event_id = await setup()
        app = await submit(apps, event_id)
        with pytest.raises(ValueError, match="saved application decision"):
            await apps.claim_notification(event_id, "10", member_id="20", revision=app["revision"])
        decision = await review(apps, event_id)
        claim = await apps.claim_notification(event_id, "10", member_id="20", revision=decision["revision"])
        await service.leave_event(await service.get(event_id), "20")
        await submit(apps, event_id, request="new")
        with pytest.raises(ManagementConflictError):
            await apps.finish_notification(event_id, "10", member_id="20", revision=decision["revision"],
                                           attempt_id=claim["attemptId"], delivered=True)
        assert (await apps.get(event_id, "20"))["status"] == "pending"
        assert "notificationState" not in (await apps.get(event_id, "20"))
    run(scenario)


def test_concurrent_notification_claims_have_only_one_send_authorization():
    async def scenario():
        service, apps, event_id = await setup()
        await submit(apps, event_id)
        decision = await review(apps, event_id)
        original = service.storage.transact
        ready = asyncio.Event()
        arrivals = 0

        async def race(*, checks, writes):
            nonlocal arrivals
            if any(key.startswith("application.v1:") and value.get("notificationState") == "claimed"
                   for key, value in writes.items()):
                arrivals += 1
                if arrivals == 2:
                    ready.set()
                await asyncio.wait_for(ready.wait(), timeout=2)
            return await original(checks=checks, writes=writes)

        service.storage.transact = race
        results = await asyncio.gather(*[apps.claim_notification(event_id, "10", member_id="20",
            revision=decision["revision"]) for _ in range(2)], return_exceptions=True)
        assert arrivals == 2
        assert sum(isinstance(item, dict) and item["sendAuthorized"] for item in results) == 1
        assert sum(isinstance(item, ManagementConflictError) for item in results) == 1
    run(scenario)


def test_notification_management_contracts_require_trusted_owner_and_never_payload_actor():
    from unittest.mock import patch
    async def scenario():
        service, apps, event_id = await setup()
        await submit(apps, event_id)
        decision = await review(apps, event_id)
        skill = create_skill()
        handlers = {}
        await skill.register(SimpleNamespace(management=SimpleNamespace(expose=lambda name, handler: handlers.update({name: handler})),
            scheduler=SimpleNamespace(register_handler=lambda *a: None)))
        claim = handlers["event-manager.application-notification-claim.v1"]
        receipt = handlers["event-manager.application-notification-result.v1"]
        payload = {"eventId": event_id, "memberId": "20", "revision": decision["revision"], "actorId": "10"}
        with patch("gamerhq_skill_event_manager.service.time.time", return_value=NOW):
            for actor in (None, 20, 30):
                assert (await claim(SimpleNamespace(storage=service.storage, actor_id=actor), payload))["code"] == "forbidden"
            owner = SimpleNamespace(storage=service.storage, actor_id=10)
            result = await claim(owner, payload)
            assert result["sendAuthorized"]
            assert (await receipt(owner, {**payload, "attemptId": "forged", "delivered": True}))["code"] == "conflict"
            assert (await receipt(owner, {**payload, "attemptId": result["attemptId"], "delivered": True}))["notificationState"] == "delivered"
    run(scenario)
