"""Runtime lifecycle and one schema for every trusted management surface."""
from __future__ import annotations

from skill_runtime import (ManagementApiContract, ManagementCollectionOperations,
    ManagementCollectionSchema, ManagementField, ManagementFieldOption, ManagementSection,
    ManagementUiSchema, SkillHealth, SkillManagementApis, SkillManifest)

from .domain import DAY_NAMES
from .service import EventService

PREFIX = "event-manager."
OPERATIONS = ("list", "get", "validate", "create", "update", "delete-preview", "delete", "history")


def field(key, label, kind="string", **kwargs):
    return ManagementField(key=key, label=label, type=kind, config_path=key, **kwargs)


FIELDS = (
    field("name", "Event name", required=True),
    field("kind", "Event type", "select", required=True, options=(
        ManagementFieldOption("once", "One-time Event"), ManagementFieldOption("recurring", "Recurring Event"))),
    field("description", "Description", "long_text"), field("game", "Game"),
    field("startDate", "First date (YYYY-MM-DD)", required=True),
    field("localTime", "Start time (HH:MM)", required=True),
    field("timezone", "Timezone", "timezone", required=True),
    field("weekdays", "Recurring weekdays", "multi_select", options=tuple(
        ManagementFieldOption(str(index), name) for index, name in enumerate(DAY_NAMES))),
    field("visibility", "Visibility", "select", options=(
        ManagementFieldOption("private", "Private"), ManagementFieldOption("public", "Public"))),
    field("maxPlayers", "Maximum players", "integer", minimum=1, maximum=500),
    field("durationMinutes", "Duration in minutes", "integer", minimum=1, maximum=1440),
    field("autoEnroll", "Automatically enroll event members", "boolean"),
    field("voiceEnabled", "Temporary voice channel", "boolean"),
    field("chatEnabled", "Persistent event chat", "boolean"),
)

SCHEMA = ManagementUiSchema(version="1", read_contract=PREFIX + "list.v1", write_contract=PREFIX + "create.v1",
    sections=(ManagementSection(id="events", title="Event Manager", description=
        "Portable preview. Discord chat and voice delivery require the managed-resource Host adapter.", fields=(
        ManagementField(key="events", label="Events", type="collection", config_path="events",
            collection=ManagementCollectionSchema(
                operations=ManagementCollectionOperations(list_contract=PREFIX+"list.v1", create_contract=PREFIX+"create.v1",
                    get_contract=PREFIX+"get.v1", validate_contract=PREFIX+"validate.v1", update_contract=PREFIX+"update.v1",
                    delete_preview_contract=PREFIX+"delete-preview.v1", delete_contract=PREFIX+"delete.v1"),
                item_fields=FIELDS, item_id_payload_key="eventId", item_read_path="event", title_path="config.name",
                status_path="status", summary_path="summary", revision_path="revision", expected_revision_key="revision",
                preview_required=True, create_request_id_key="requestId")),)),))


class EventManagerSkill:
    manifest = SkillManifest(id="event-manager", name="Event Manager", version="0.1.0", runtime_api_version="1",
        description="Persistent events and internal occurrences; Discord resource adapter pending.", author="GamerHQ",
        permissions=("storage.skill", "storage.atomic", "scheduler.jobs"),
        management_apis=SkillManagementApis(exposes=tuple(ManagementApiContract(PREFIX + op + ".v1") for op in OPERATIONS)),
        management_ui=SCHEMA)

    async def register(self, ctx):
        for operation in OPERATIONS:
            async def handler(context, payload, op=operation):
                return await self.handle(context, op, payload)
            ctx.management.expose(PREFIX + operation + ".v1", handler)
        ctx.scheduler.register_handler("event-manager.materialize.v1", self.tick)

    async def handle(self, ctx, op, payload):
        service = EventService(ctx.storage)
        if op == "list":
            return {"events": await service.list()}
        if op == "validate":
            return await service.validate(payload)
        if op == "create":
            if not payload.get("requestId"):
                raise ValueError("Creation requires a stable requestId for safe retries.")
            return {"event": await service.create(payload)}
        if op == "update":
            return {"event": await service.update(payload)}
        event = await service.get(payload["eventId"])
        if op == "get":
            # Editable fields are flat; returned state retains separate mappings.
            return {"event": {**event["config"], "id": event["id"], "revision": event["revision"]}, "state": service.present(event)}
        if op == "history":
            return {"occurrences": await service.occurrences(event["id"]), "changes": event.get("changes", [])}
        if op == "delete-preview":
            return {"eventId": event["id"], "revision": event["revision"], "retention": "All history and Discord resources retained."}
        if op == "delete":
            return {"event": await service.set_status(event["id"], payload.get("revision"), "deleted")}
        raise ValueError("Unsupported management operation.")

    async def tick(self, ctx, _payload):
        service = EventService(ctx.storage)
        for event in await service.list():
            await service.materialize(event["id"])

    async def enable(self, ctx):
        await self.start(ctx)

    async def disable(self, ctx):
        await self.stop(ctx)

    async def start(self, ctx):
        await ctx.scheduler.upsert_job(key="event-manager.materialize", handler_id="event-manager.materialize.v1",
            schedule={"type": "interval", "seconds": 300}, payload={})

    async def stop(self, ctx):
        await ctx.scheduler.remove_job(key="event-manager.materialize")

    async def health_check(self, ctx):
        await ctx.storage.list_keys(prefix="event.v2:", limit=1)
        return SkillHealth("degraded", "Domain storage ready; Discord resource adapter and V1 cutover not accepted.")
