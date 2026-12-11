"""Offline native completion evidence over the existing occurrence lifecycle."""
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from skill_runtime import ManagementConflictError
from gamerhq_skill_event_manager.service import EventService
from gamerhq_skill_event_manager.completion import CompletionService
from gamerhq_skill_event_manager import create_skill
from test_domain import config, timestamp
from test_service import Storage, run


async def fixture(*, official=False, early=False, old_active=False, cancelled=False):
    clock = [timestamp("2030-01-06T00:00")]
    storage = Storage()
    service = EventService(storage, clock=lambda: clock[0])
    event = await service.create({**config(kind="once", weekdays=[], startDate="2030-01-07").to_dict(),
        "ownerId":"100", "members":["100","200"], "requestId":"completion-fixture"}, official=official)
    row = (await service.materialize(event["id"]))[0]
    clock[0] = row["startAt"] - (1 if early else 0)
    row = await service.transition(event["id"], row["startAt"], "active", revision=row["revision"])
    if old_active:
        row.pop("completionSnapshot", None)
        storage.data["occurrence.v2:"+row["id"]] = row
    clock[0] = row["startAt"] + event["config"]["durationMinutes"]*60
    row = await service.transition(event["id"], row["startAt"], "cancelled" if cancelled else "completed",
        revision=row["revision"])
    authority = SimpleNamespace(allows=AsyncMock(return_value=True))
    ctx = SimpleNamespace(guild_id=1, actor_id=100, storage=storage, management_authority=authority)
    trusted = SimpleNamespace(guild_id=1, actor_id=None, storage=storage)
    draft = {"eventId":event["id"],"startAt":row["startAt"],"eventRevision":event["revision"],"revision":row["revision"]}
    return storage, service, clock, ctx, trusted, draft


def test_expiry_and_registration_are_not_evidence_explicit_attestation_is_immutable():
    async def scenario():
        storage, service, _, ctx, trusted, draft = await fixture(official=True)
        producer = CompletionService(service)
        assert (await producer.handle(trusted,"completion-pending",{}))["receipts"] == []
        before = storage.data.copy()
        preview = await producer.handle(ctx,"completion-preview",draft)
        assert preview["participants"] == ["100","200"]
        assert preview["attendance"] == []
        assert storage.data == before
        confirmed = {**draft, "attendance":["200","100"],"hostSuccessful":True}
        receipt = await producer.handle(ctx,"completion-confirm",confirmed)
        assert receipt["deliveryState"] == "pending"
        pending = await CompletionService(service).handle(trusted,"completion-pending",{})
        evidence, = pending["receipts"]
        assert evidence == {"receiptId":receipt["receiptId"], "guildId":1,"eventId":draft["eventId"],
            "startAt":draft["startAt"],"completedAt":preview["completedAt"],"status":"completed",
            "attendance":["100","200"],"confirmedHostId":"100","official":True}
        assert await producer.handle(ctx,"completion-confirm",confirmed) == receipt
        with pytest.raises(ManagementConflictError):
            await producer.handle(ctx,"completion-confirm",{**confirmed,"attendance":["100"]})
        assert (await service.occurrences(draft["eventId"]))[0]["attendance"] == []
        for _ in range(2):
            assert (await CompletionService(service).handle(trusted,"completion-ack",
                {"receiptId":receipt["receiptId"]}))["acknowledged"]
        assert (await producer.handle(trusted,"completion-pending",{}))["receipts"] == []
        assert (await producer.handle(ctx,"completion-confirm",confirmed))["deliveryState"] == "acknowledged"
        assert storage.data["completion.v1:"+receipt["receiptId"]]["evidence"] == evidence
    run(scenario)


@pytest.mark.parametrize("options", [{"early":True},{"old_active":True},{"cancelled":True}])
def test_unproven_or_cancelled_lifecycle_never_enrolled(options):
    async def scenario():
        storage, service, _, ctx, trusted, draft = await fixture(**options)
        producer = CompletionService(service)
        with pytest.raises(ValueError):
            await producer.handle(ctx,"completion-confirm",{**draft,"attendance":["100"],"hostSuccessful":True})
        assert (await producer.handle(trusted,"completion-pending",{}))["receipts"] == []
    run(scenario)


def test_authority_validation_stale_revision_and_tenant_delivery_denial():
    async def scenario():
        storage, service, clock, ctx, trusted, draft = await fixture(official=True)
        producer = CompletionService(service)
        data = {**draft,"attendance":["100","200"],"hostSuccessful":True}
        for actor in (None,200,True):
            other = SimpleNamespace(guild_id=1,actor_id=actor,management_authority=ctx.management_authority)
            with pytest.raises(PermissionError):
                await producer.handle(other,"completion-preview",draft)
        ctx.management_authority.allows.return_value = False
        with pytest.raises(PermissionError):
            await producer.handle(ctx,"completion-confirm",data)
        ctx.management_authority.allows.return_value = True
        with pytest.raises(ManagementConflictError):
            await producer.handle(ctx,"completion-confirm",{**data,"revision":0})
        for overrides in ({"attendance":["300"]},{"attendance":["200"]},{"hostSuccessful":"yes"},
                {"guildId":2},{"attendance":["0100"]},{"attendance":[]}):
            with pytest.raises(ValueError):
                await producer.handle(ctx,"completion-confirm",{**data,**overrides})
        receipt = await producer.handle(ctx,"completion-confirm",data)
        with pytest.raises(PermissionError):
            await producer.handle(ctx,"completion-pending",{})
        with pytest.raises(PermissionError):
            await producer.handle(ctx,"completion-ack",{"receiptId":receipt["receiptId"]})
        foreign=SimpleNamespace(guild_id=2,actor_id=None)
        with pytest.raises(ValueError):
            await producer.handle(foreign,"completion-ack",{"receiptId":receipt["receiptId"]})
        with pytest.raises(ManagementConflictError):
            await producer.handle(foreign,"completion-pending",{})
    run(scenario)


def test_pending_pagination_ack_and_expired_confirmation():
    async def scenario():
        storage, service, clock, ctx, trusted, draft = await fixture()
        producer = CompletionService(service)
        clock[0] += 72*3600
        with pytest.raises(ValueError):
            await producer.handle(ctx,"completion-preview",draft)
        clock[0] -= 72*3600
        receipt = await producer.handle(ctx,"completion-confirm",{**draft,"attendance":["200"],"hostSuccessful":False})
        # Another tenant-local immutable receipt from a distinct occurrence.
        old = storage.data["completion.v1:"+receipt["receiptId"]]
        ident = "other-fixture:123"
        storage.data["completion.v1:"+ident] = {**old,"evidence":{**old["evidence"],"receiptId":ident}}
        storage.data["completion-pending.v1:"+ident] = {"receiptId":ident}
        page = await producer.handle(trusted,"completion-pending",{"limit":1})
        assert page["nextCursor"] == receipt["receiptId"]
        second = await producer.handle(trusted,"completion-pending",{"after":page["nextCursor"],"limit":1})
        assert second["receipts"][0]["receiptId"] == ident
        assert second["nextCursor"] is None
        assert {"event-manager."+op+".v1" for op in ("completion-preview","completion-confirm","completion-pending","completion-ack")} <= {
            item.id for item in create_skill().manifest.management_apis.exposes}
    run(scenario)
