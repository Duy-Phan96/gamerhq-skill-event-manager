"""Runtime lifecycle and one schema for every trusted management surface."""
from __future__ import annotations
from datetime import datetime, timedelta, timezone
import hmac
import re

from skill_runtime import (ManagementApiContract, ManagementCollectionOperations, ManagementConflictError,
    ManagementCollectionSchema, ManagementField, ManagementFieldOption, ManagementSection,
    ManagementUiSchema, SkillHealth, SkillManagementApis, SkillManifest)

from .domain import DAY_NAMES, member_ids
from .applications import ApplicationService
from .application_policy import editor_policy, requires_application
from .service import DEFAULT_INVITATION_TTL_HOURS, EventService
from . import official_authority as official
from .completion import COMPLETION_OPERATIONS, CompletionService
from .moderation import MODERATION_OPERATIONS, ModerationService
from .direct_invites import can_issue, canonical_member, DirectInviteService, INVITE_OPERATIONS
from .voice_lifecycle import handle_voice_join
from .reminders import REMINDER_OPERATIONS, ReminderService
from . import event_voice
from . import appreciation

PREFIX = "event-manager."
OPERATIONS = ("list", "get", "validate", "create", "update", "delete-preview", "delete", "history", "migrate-plan", "set-active",
    "participate", "attendance", "transition", "reconcile", "resolve-legacy", "join-code", "describe",
    "occurrences-list", "occurrences-get", "occurrences-validate", "occurrences-update", "occurrences-delete-preview", "occurrences-delete",
    "attendance-plan", "attendance-save", "my-events", "invitations", "invite-response", "leave-membership",
    "cleanup-list", "cleanup-preview", "cleanup", "delete-retire-preview", "delete-retire",
    "application-preview", "application-submit", "application-get", "application-mine",
    "application-list", "application-review", "application-withdraw",
    "application-notification-claim", "application-notification-result",
    "official-mine", "official-reassign-preview", "official-reassign") + COMPLETION_OPERATIONS + MODERATION_OPERATIONS + INVITE_OPERATIONS + ("voice-join", "event-voice-join", "event-voice-retire") + REMINDER_OPERATIONS + appreciation.OPERATIONS
APPLICATION_OPERATIONS = frozenset(op for op in OPERATIONS if op.startswith("application-"))
MEMBER_OPERATIONS = frozenset(("attendance-plan", "attendance-save", "my-events", "invitations", "invite-response", "leave-membership")) | APPLICATION_OPERATIONS


def signed_actor(actor):
    return type(actor) is int and 0 < actor < 2**64


def roster_ids(value):
    return member_ids([part.strip() for part in value.split(",") if part.strip()] if isinstance(value, str) else value)


async def consent_payload(service, payload, *, allow_direct=False):
    """New roster entries become invitations unless an authorized host adds them directly.

    ``directMembers`` is the Host's explicit request. It is honoured only for an
    actor who may issue invitations for this event, and never where players have
    to apply; otherwise the entries stay invitations.
    """
    direct = payload.get("directMembers", False)
    if type(direct) is not bool:
        raise ValueError("Direct members must be boolean.")
    payload = {key: value for key, value in payload.items() if key != "directMembers"}
    existing = await service.get(payload["eventId"]) if payload.get("eventId") else {}
    existing_members = set(existing.get("members", ()))
    requested = set(roster_ids(payload.get("members", sorted(existing_members))))
    pending = service.pending_invitee_ids(existing) if existing else []
    invited = set(roster_ids(payload.get("invited", pending)))
    config = {**existing.get("config", {}), **payload}
    if direct and allow_direct is True and not requires_application(config):
        if not all(canonical_member(user) for user in requested - existing_members):
            raise ValueError("Choose current server members.")
        return {**payload, "members": sorted(requested), "invited": sorted(invited - requested)}
    return {**payload, "members": sorted(requested & existing_members),
            "invited": sorted(invited | (requested - existing_members - {payload.get("ownerId")}))}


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
    field("lastDate", "Last date (YYYY-MM-DD, empty = no end)"),
    field("visibility", "Visibility", "select", options=(
        ManagementFieldOption("private", "Private"), ManagementFieldOption("public", "Public"))),
    field("maxPlayers", "Maximum players", "integer", minimum=1, maximum=500),
    field("durationMinutes", "Duration in minutes", "integer", minimum=1, maximum=1440),
    field("voiceEnabled", "Temporary voice channel", "boolean"),
    field("remindersEnabled", "Session reminders", "boolean"),
    field("voiceLeadMinutes", "Reminder lead time (minutes)", "integer", minimum=0, maximum=120),
    field("voiceOpenLeadMinutes", "Voice channel opening lead time (minutes)", "integer", minimum=0, maximum=120),
    field("chatEnabled", "Persistent event chat", "boolean"),
    field("members", "Current members (new entries receive invitations)", "long_text"),
    field("invited", "Pending invitations", "long_text"),
)

SCHEMA = ManagementUiSchema(version="1", read_contract=PREFIX + "list.v1", write_contract=PREFIX + "create.v1",
    sections=(ManagementSection(id="events", title="Event Manager", description=
        "Create and edit one persistent event area with separate internal occurrences.", fields=(
        ManagementField(key="events", label="Events", type="collection", config_path="events",
            collection=ManagementCollectionSchema(
                operations=ManagementCollectionOperations(list_contract=PREFIX+"list.v1", create_contract=PREFIX+"create.v1",
                    get_contract=PREFIX+"get.v1", validate_contract=PREFIX+"validate.v1", update_contract=PREFIX+"update.v1",
                    set_active_contract=PREFIX+"set-active.v1",
                    delete_preview_contract=PREFIX+"delete-preview.v1", delete_contract=PREFIX+"delete.v1"),
                item_fields=FIELDS, item_id_payload_key="eventId", item_read_path="event", title_path="config.name",
                status_path="status", summary_path="summary", revision_path="revision", expected_revision_key="revision",
                preview_required=True, create_request_id_key="requestId")),
        ManagementField(key="occurrences", label="Occurrence participation", type="collection", config_path="occurrences",
            collection=ManagementCollectionSchema(operations=ManagementCollectionOperations(
                list_contract=PREFIX+"occurrences-list.v1", get_contract=PREFIX+"occurrences-get.v1",
                validate_contract=PREFIX+"occurrences-validate.v1", update_contract=PREFIX+"occurrences-update.v1",
                delete_preview_contract=PREFIX+"occurrences-delete-preview.v1", delete_contract=PREFIX+"occurrences-delete.v1"),
                item_fields=(field("participants", "Participants (comma-separated Discord IDs)", "long_text"),),
                item_id_payload_key="occurrenceId", item_read_path="occurrence", title_path="name", status_path="status",
                revision_path="revision", expected_revision_key="revision", preview_required=True)),)),))


class EventManagerSkill:
    manifest = SkillManifest(id="event-manager", name="Event Manager", version="0.1.17", runtime_api_version="1",
        description="Persistent events, managed community areas and internal occurrences.", author="GamerHQ",
        permissions=("storage.skill", "storage.atomic", "scheduler.jobs", "discord.resources.manage"),
        management_apis=SkillManagementApis(exposes=tuple(ManagementApiContract(PREFIX + op + ".v1") for op in OPERATIONS)),
        management_ui=SCHEMA)

    async def register(self, ctx):
        for operation in OPERATIONS:
            async def handler(context, payload, op=operation):
                if op not in MEMBER_OPERATIONS:
                    return await self.handle(context, op, payload)
                try:
                    return await self.handle(context, op, payload)
                except ManagementConflictError as error:
                    return {"error": str(error), "code": "conflict"}
                except PermissionError as error:
                    return {"error": str(error), "code": "forbidden"}
                except ValueError as error:
                    return {"error": str(error), "code": "validation"}
            ctx.management.expose(PREFIX + operation + ".v1", handler)
        ctx.scheduler.register_handler("event-manager.materialize.v1", self.tick)

    async def handle(self, ctx, op, payload):
        service = EventService(ctx.storage)
        actor = getattr(ctx, "actor_id", None)
        if op in COMPLETION_OPERATIONS:
            return await CompletionService(service).handle(ctx, op, payload)
        if op in appreciation.OPERATIONS:
            return await appreciation.handle(ctx, service, op, payload)
        if op in MODERATION_OPERATIONS:
            return await ModerationService(service).handle(ctx, op, payload)
        if op in INVITE_OPERATIONS:
            return await DirectInviteService(service).handle(ctx, op, payload)
        if op == "event-voice-join":
            return await event_voice.join(ctx, service, payload)
        if op == "event-voice-retire":
            return await event_voice.retire_departed(ctx, service, payload)
        if op == "voice-join":
            return await handle_voice_join(ctx, service, payload)
        if op in REMINDER_OPERATIONS:
            return await ReminderService(service).handle(ctx, op, payload)
        if op == "official-mine":
            await official.require(ctx, official.ORGANIZE)
            admin = await official.allows(ctx, official.ADMINISTER)
            return {"events": [{"eventId": event["id"], "name": event["config"]["name"],
                                "revision": event["revision"], "status": event["status"],
                                "organizerId": event.get("ownerId"), "visibility": event["config"]["visibility"]}
                    for event in await service.list() if event.get("official") is True
                    and (admin or event.get("ownerId") == str(actor))]}
        if op in ("official-reassign-preview", "official-reassign"):
            event, organizer = await official.assignment(ctx, service, payload)
            if op == "official-reassign-preview":
                return {"eventId": event["id"], "revision": event["revision"],
                        "organizerId": organizer, "currentOrganizerId": event.get("ownerId")}
            changed = await service.reassign_official(event["id"], revision=event["revision"],
                                                      organizer_id=organizer)
            return {"event": changed, "synchronizationPending": True}
        if op in MEMBER_OPERATIONS:
            if actor is None:
                raise PermissionError("A signed-in server member is required.")
            actor = str(actor)
            if op in APPLICATION_OPERATIONS:
                apps = ApplicationService(service)
                if op == "application-mine":
                    return {"applications": await apps.mine(actor)}
                event_id = payload["eventId"]
                if op in ("application-list", "application-review", "application-notification-claim",
                          "application-notification-result"):
                    target = await service.get(event_id)
                    await official.require_manager(ctx, target)
                if op == "application-preview":
                    return await apps.preview(event_id, actor, answers=payload.get("answers"))
                if op == "application-submit":
                    return await apps.submit(event_id, actor, event_revision=payload["eventRevision"],
                        request_id=payload["requestId"], answers=payload.get("answers", {}))
                if op == "application-get":
                    return await apps.get(event_id, actor)
                if op == "application-list":
                    return await apps.list(event_id, actor, after=payload.get("after", ""), limit=payload.get("limit", 20))
                if op == "application-review":
                    return await apps.review(event_id, actor, member_id=payload["memberId"],
                        event_revision=payload["eventRevision"], revision=payload["revision"], accept=payload["accept"])
                if op == "application-notification-claim":
                    return await apps.claim_notification(event_id, actor, member_id=payload["memberId"],
                        revision=payload["revision"])
                if op == "application-notification-result":
                    return await apps.finish_notification(event_id, actor, member_id=payload["memberId"],
                        revision=payload["revision"], attempt_id=payload["attemptId"], delivered=payload["delivered"])
                return await apps.withdraw(event_id, actor, revision=payload["revision"])
            if op == "leave-membership":
                if type(payload.get("revision")) is not int:
                    raise ValueError("Review the membership confirmation again.")
                return {"message": await service.attendance_action(payload["eventId"], actor, "leave-series",
                                                                  revision=payload["revision"])}
            if op == "my-events":
                return {"events": [{"eventId": event["id"], "name": event["config"]["name"]}
                    for event in await service.list() if actor in event["members"] or actor == event.get("ownerId")]}
            if op == "invitations":
                return {"invitations": await service.pending_invitations(actor)}
            if op == "invite-response":
                return await service.respond_to_invitation(payload["eventId"], actor,
                    revision=payload["revision"], accept=payload["accept"])
            if op == "attendance-save":
                return await service.save_attendance(payload["eventId"], actor,
                    revision=payload["revision"], changes=payload["changes"])
            target = await service.get(payload["eventId"])
            manager = (await official.manager(ctx, target) if target.get("official") is True
                       else payload.get("manager") is True)
            return await service.attendance_plan(payload["eventId"], actor, days=payload.get("days", 14),
                                                 manager=manager)
        if op == "describe":
            tomorrow = (datetime.now(timezone.utc) + timedelta(days=1)).date().isoformat()
            result = {"defaultDraft": {"name": "New Event", "kind": "once", "startDate": tomorrow, "localTime": "19:00",
                "timezone": "UTC", "weekdays": [], "description": "", "game": "", "visibility": "private", "maxPlayers": 5,
                "durationMinutes": 120, "voiceEnabled": True, "voiceLeadMinutes": 15, "voiceOpenLeadMinutes": 15,
                "remindersEnabled": False, "chatEnabled": True,
                "members": "", "invited": "", "convertLegacySchedule": False},
                "participationPolicy": editor_policy()}
            if await official.allows(ctx, official.ORGANIZE):
                result["officialPolicy"] = {"version": 1, "field": "official",
                                            "canCreate": True,
                                            "canReassign": await official.allows(ctx, official.ADMINISTER)}
            return result
        if op == "migrate-plan":
            from .import_v1 import build_import
            return build_import(payload["snapshot"], guild_id=ctx.guild_id, decisions=payload.get("decisions"), now=service.clock())
        if op == "join-code":
            code = payload.get("code", "")
            actor = getattr(ctx, "actor_id", None)
            if actor is None or not isinstance(code, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", code):
                raise ValueError("Invitation is unavailable.")
            async for key in service.keys("legacy.v1:events:"):
                source = await ctx.storage.get(key)
                token = source.get("share_token") or ""
                if not source.get("share_enabled") or not isinstance(token, str) or not hmac.compare_digest(token.encode(), code.encode()):
                    continue
                alias = await ctx.storage.get("legacy-reference.v1:" + str(source["id"]))
                event = await service.get(alias["eventId"])
                rows = await service.occurrences(event["id"])
                row = next((value for value in rows if value["startAt"] == alias["startAt"]), None)
                if event["status"] != "active" or event["config"]["visibility"] != "private" or not row or row["status"] not in ("scheduled", "active") or row["startAt"] + row.get("configSnapshot", event["config"])["durationMinutes"] * 60 <= service.clock():
                    break
                if requires_application(event["config"]):
                    raise ValueError("This event requires an application.")
                members = sorted(set(row["participants"]) | {str(actor)})
                await service.participate(event["id"], row["startAt"], members, revision=row["revision"], expected_event=event)
                return {"eventId": event["id"], "startAt": row["startAt"], "synchronizationPending": True}
            raise ValueError("Invitation is unavailable.")
        if op == "resolve-legacy":
            return await ctx.storage.get("legacy-reference.v1:" + str(int(payload["legacyEventId"]))) or {}
        if op == "cleanup-list":
            return {"events": [event for event in await service.list(include_deleted=True)
                               if service.retained_native_area(event)
                               and (event.get("official") is not True or await official.allows(ctx, official.ADMINISTER))]}
        if op == "list":
            events = [event for event in await service.list() if await official.visible(ctx, service, event)]
            occurrences = []
            for index, event in enumerate(events):
                rows = await service.occurrences(event["id"])
                events[index] = await official.presentation(ctx, service.present(event, occurrences=rows))
                for row in rows:
                    occurrences.append({**row, "name": event["config"]["name"] + " · " + datetime.fromtimestamp(row["startAt"], timezone.utc).isoformat()})
            return {"events": events, "occurrences": occurrences}
        if op == "occurrences-list":
            return {"occurrences": (await self.handle(ctx, "list", {}))["occurrences"]}
        if op.startswith("occurrences-"):
            event_id, stamp = str(payload["occurrenceId"]).rsplit(":", 1)
            event = await service.get(event_id)
            if op == "occurrences-get":
                await official.require_visible(ctx, service, event)
            else:
                await official.require_manager(ctx, event)
            row = next((row for row in await service.occurrences(event_id) if row["startAt"] == int(stamp)), None)
            if row is None:
                raise ValueError("Occurrence does not exist in this tenant.")
            if op == "occurrences-get":
                return {"occurrence": {**row, "participants": ",".join(row["participants"])}}
            if op == "occurrences-delete-preview":
                if event["status"] == "deleted" or row["status"] not in ("scheduled", "active"):
                    raise ValueError("This session has already ended.")
                return {"revision": row["revision"], "retention": "The event, future sessions, chat and attendance history will be kept."}
            if op == "occurrences-delete":
                return {"occurrence": await service.transition(event_id, int(stamp), "cancelled", revision=payload["revision"],
                    event_revision=event["revision"] if event.get("official") is True else None),
                        "synchronizationPending": True}
            raw = payload.get("participants", [])
            members = member_ids([part.strip() for part in raw.split(",") if part.strip()] if isinstance(raw, str) else raw)
            if event["status"] != "active" or len(members) > event["config"]["maxPlayers"] or row["status"] not in ("scheduled", "active"):
                raise ValueError("Occurrence participation is unavailable or exceeds capacity.")
            if type(payload.get("revision")) is not int or payload["revision"] != row["revision"]:
                raise ManagementConflictError("Occurrence changed; reload.")
            if op == "occurrences-validate":
                if requires_application(event["config"]):
                    service.revise_participation(event, row, members, payload["revision"])
                return {"summary": f"{len(members)} participants for this occurrence; other occurrences remain unchanged."}
            return {"occurrence": await service.participate(event_id, int(stamp), members, revision=payload["revision"],
                    expected_event=event if event.get("official") is True else None), "synchronizationPending": True}
        if op == "validate":
            payload, classification, existing = await official.editor_payload(ctx, service, op, payload)
            if actor is not None and not payload.get("eventId"):
                payload = {**payload, "ownerId": str(actor)}
            allow = await can_issue(ctx, existing) if payload.get("eventId") else signed_actor(actor)
            result = await service.validate(await consent_payload(service, payload, allow_direct=allow))
            if classification:
                result["official"] = True
            return result
        if op == "create":
            if not payload.get("requestId"):
                raise ValueError("Creation requires a stable requestId for safe retries.")
            payload, classification, _ = await official.editor_payload(ctx, service, op, payload)
            if actor is not None:
                payload["ownerId"] = str(actor)
            event = await service.create(await consent_payload(service, payload, allow_direct=signed_actor(actor)),
                                         legacy_retry_payload=payload if actor is None else None,
                                         official=classification,
                                         direct_invites=signed_actor(actor))
            await service.materialize(event["id"])
            return {"event": event, "synchronizationPending": True}
        if op == "update":
            payload, classification, existing = await official.editor_payload(ctx, service, op, payload)
            issue_direct = await can_issue(ctx, existing)
            changes = await consent_payload(service, payload, allow_direct=issue_direct)
            event = await service.update(changes,
                                         expected_event=existing if classification or issue_direct else None,
                                         direct_invites=issue_direct,
                                         rejoining=changes["members"] if issue_direct else ())
            return {"event": event, "synchronizationPending": True}
        event = await service.get(payload["eventId"])
        if event.get("official") is True:
            if op in ("get", "history"):
                await official.require_visible(ctx, service, event)
            elif op == "reconcile":
                # Trusted Host projection recovery remains actorless. Member
                # calls require current visibility; departed private members
                # reconcile through the Host's trusted continuation.
                await official.require_visible(ctx, service, event)
            elif op not in ("attendance",):
                if op in ("cleanup", "cleanup-preview"):
                    await official.require(ctx, official.ADMINISTER)
                else:
                    await official.require_manager(ctx, event)
        if op == "get":
            # Editable fields are flat; returned state retains separate mappings.
            event = await service.refresh_invitations(event)
            config = event["config"]
            result = {"event": {**config,
                "remindersEnabled": config.get("remindersEnabled", config["voiceEnabled"]),
                "lastDate": config.get("lastDate", ""),
                "voiceOpenLeadMinutes": config.get("voiceOpenLeadMinutes", config["voiceLeadMinutes"]),
                "members": ",".join(event["members"]), "invited": ",".join(service.pending_invitee_ids(event)),
                "invitationTtlHours": event.get("invitationTtlHours", DEFAULT_INVITATION_TTL_HOURS),
                "convertLegacySchedule": False, "id": event["id"], "revision": event["revision"]},
                "guildId": str(ctx.guild_id) if hasattr(ctx, "guild_id") else None}
            history = await service.history(event["id"])
            result["state"] = await official.presentation(ctx, service.present(event, occurrences=history["occurrences"]))
            if event.get("official") is True:
                result["event"]["official"] = True
            result["history"] = {"occurrences": history["occurrences"][-50:], "changes": history["changes"][-20:],
                "truncated": len(history["occurrences"]) > 50 or len(history["changes"]) > 20}
            return result
        if op == "history":
            return await service.history(event["id"])
        if op == "set-active":
            if type(payload.get("active")) is not bool:
                raise ValueError("Active must be boolean.")
            return {"event": await service.set_status(event["id"], payload["revision"], "active" if payload["active"] else "paused")}
        if op == "attendance":
            actor = getattr(ctx, "actor_id", None)
            if actor is None:
                raise PermissionError("A signed-in event member is required.")
            return {"message": await service.attendance_action(event["id"], str(actor), payload["action"],
                start_at=payload.get("startAt"), revision=payload.get("revision"))}
        if op == "participate":
            return {"occurrence": await service.participate(event["id"], payload["startAt"], payload["members"],
                    revision=payload["revision"], expected_event=event if event.get("official") is True else None)}
        if op == "transition":
            return {"occurrence": await service.transition(event["id"], payload["startAt"], payload["status"],
                    revision=payload["revision"], attendance=payload.get("attendance"),
                    event_revision=event["revision"] if event.get("official") is True else None)}
        if op == "reconcile":
            if ctx.resources is None:
                raise ValueError("Host managed resources are unavailable.")
            return {"event": await service.reconcile(event["id"], ctx.resources)}
        if op == "cleanup-preview":
            if not service.retained_native_area(event):
                raise ValueError("This event is not eligible for native retained-area cleanup.")
            return {"eventId": event["id"], "revision": event["revision"],
                    "retention": "The retained native event text channel and its messages will be deleted. Database history remains."}
        if op == "cleanup":
            return {"event": await service.request_retained_area_cleanup(event["id"], payload.get("revision"))}
        if op == "delete-preview":
            return {"eventId": event["id"], "revision": event["revision"], "retention": "All history and Discord resources retained."}
        if op == "delete-retire-preview":
            imported = any(key in event for key in ("legacy", "legacyEventIds", "legacyRecurrence"))
            retention = ("History and imported Discord text area retained for separate owner review." if imported else
                         "History retained. The native event text channel and its messages will be deleted; occupied voice is retired when safe.")
            return {"eventId": event["id"], "revision": event["revision"], "retention": retention}
        if op in ("delete", "delete-retire"):
            return {"event": await service.set_status(event["id"], payload.get("revision"), "deleted",
                                                      retire_native=op == "delete-retire")}
        raise ValueError("Unsupported management operation.")

    async def tick(self, ctx, _payload):
        service = EventService(ctx.storage)
        failure = None
        for event in await service.list(include_deleted=True):
            try:
                event = await service.refresh_invitations(await service.get(event["id"]))
                await self.tick_event(service, event, ctx.resources)
            except Exception as error:
                if failure is None:
                    failure = error
        if failure is not None:
            raise failure

    async def tick_event(self, service, event, resources):
        await service.materialize(event["id"])
        now = service.clock()
        for occurrence in await service.occurrences(event["id"]):
            ends = occurrence["startAt"] + occurrence.get("configSnapshot", event["config"])["durationMinutes"] * 60
            target = None
            if occurrence["status"] == "scheduled" and (event["status"] == "deleted" or occurrence["startAt"] <= now):
                target = "active" if event["status"] == "active" and now < ends else "cancelled"
            elif occurrence["status"] == "active":
                if event["status"] == "deleted":
                    target = "cancelled"
                elif now >= ends:
                    target = "completed"
            if target is not None:
                await service.transition(event["id"], occurrence["startAt"], target,
                                         revision=occurrence["revision"], event_revision=event["revision"])
        await service.expire_finished_once(event["id"])
        await ApplicationService(service).close_stale(event["id"])
        if resources is not None:
            await service.reconcile(event["id"], resources)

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
        if ctx.resources is None:
            return SkillHealth("degraded", "Host managed resources unavailable.")
        try:
            health = await ctx.resources.health()
            if health.get("state") != "PASS":
                return SkillHealth("degraded", "Host managed-resource synchronization requires attention.")
        except (PermissionError, ValueError):
            return SkillHealth("degraded", "Host resource policy requires configuration.")
        claims = await ctx.storage.list_keys(prefix="effect.v1:", limit=1)
        if claims:
            return SkillHealth("degraded", "Interrupted resource synchronization requires Host recovery verification.")
        return SkillHealth("PASS", "Domain storage, scheduling and Host managed-resource policy ready.")
