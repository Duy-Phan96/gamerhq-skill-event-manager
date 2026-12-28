"""Application operations through namespace-scoped public atomic storage."""
from __future__ import annotations

import copy
import hashlib
import json
import re
import time
import uuid
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from skill_runtime import ManagementConflictError
from .domain import EventConfig, integer, member_ids
from .application_policy import DIRECT_JOIN, requires_application, terms
from .completion import lifecycle_evidence
from .direct_invites import chat_grants, revise_grants, prune_grants
from .voice_lifecycle import voice_members, valid_voice, initial_grace, join_candidate
from . import event_voice

ID = re.compile(r"^[a-zA-Z0-9-]{1,64}$")
SCHEDULE_FIELDS = ("kind", "startDate", "localTime", "timezone", "weekdays")
ATTENDANCE_WINDOWS = (14, 28)
DEFAULT_INVITATION_TTL_HOURS = 168
MAX_INVITATION_TTL_HOURS = 720
COMPLETED_EVENT_RETENTION_SECONDS = 3 * 86400


class EventService:
    def __init__(self, storage, *, clock=None):
        self.storage = storage
        self.clock = clock or (lambda: int(time.time()))

    def key(self, event_id):
        if not isinstance(event_id, str) or not ID.fullmatch(event_id):
            raise ValueError("Invalid event ID.")
        return "event.v2:" + event_id

    async def keys(self, prefix):
        after = ""
        while True:
            page = await self.storage.list_keys(prefix=prefix, after=after, limit=100)
            for key in page:
                yield key
            if len(page) < 100:
                return
            after = page[-1]

    async def get(self, event_id):
        event = await self.storage.get(self.key(event_id))
        if event is None:
            raise ValueError("Event does not exist in this tenant.")
        return event

    async def list(self, *, include_deleted=False):
        result = []
        async for key in self.keys("event.v2:"):
            event = await self.storage.get(key)
            if event and (include_deleted or event["status"] != "deleted"):
                result.append(self.present(event))
        return result

    def present(self, event, *, occurrences=()):
        now = self.clock()
        preview = EventConfig.parse(event["config"]).preview(now, independent_first=event.get("independentFirst", False))
        if event.get("legacyRecurrence") and preview["nextOccurrence"] is not None:
            after = max(self.clock(), preview["nextOccurrence"] - 1)
            times = self.schedule(event, after=after, through=after + 8 * 86400)
            preview["nextOccurrence"] = times[0] if times else None
            preview["upcomingOccurrences"] = times[:3]
        cancelled = {row["startAt"] for row in occurrences if row["status"] == "cancelled"}
        upcoming = set(preview["upcomingOccurrences"]) - cancelled
        upcoming.update(row["startAt"] for row in occurrences if row["status"] == "scheduled" and row["startAt"] > now)
        preview["upcomingOccurrences"] = sorted(upcoming)[:3] if event["status"] != "deleted" else []
        preview["nextOccurrence"] = next(iter(preview["upcomingOccurrences"]), None)
        current = self.current_session(event, occurrences, now)
        session = {"startAt": current["startAt"], "registered": len(current["participants"]),
                   "capacity": event["config"]["maxPlayers"]} if current else None
        state = copy.deepcopy(event)
        state.pop("invitationExpiresAt", None)
        state.pop("applicationInviteGenerations", None)
        return {**state, "invited": self.pending_invitee_ids(event, now=now),
                "active": event["status"] == "active", "nextSession": session, **preview}

    @staticmethod
    def current_session(event, rows, now):
        if event["status"] == "deleted":
            return None
        return min((row for row in rows if row["status"] in ("active", "scheduled")
                    and row["startAt"] + row.get("configSnapshot", event["config"])["durationMinutes"] * 60 > now),
                   key=lambda row: row["startAt"], default=None)

    def draft(self, payload):
        config = {k: v for k, v in payload.items() if k not in ("eventId", "revision", "members", "invited",
                  "requestId", "ownerId", "convertLegacySchedule", "invitationTtlHours", "directMembers")}
        # Select-option values are strings in Management UI Schema V1.
        if isinstance(config.get("weekdays"), (list, tuple)):
            config["weekdays"] = [int(d) if isinstance(d, str) and d in "0123456" and len(d) == 1 else d for d in config["weekdays"]]
        return EventConfig.parse(config)

    async def validate(self, payload, *, require_future=True, application_acceptance=False):
        event_id = payload.get("eventId")
        existing = await self.get(event_id) if event_id else None
        payload = dict(payload)
        if existing:
            previous = existing["config"]
            if "participationMode" not in payload and "participationMode" in previous:
                payload["participationMode"] = previous["participationMode"]
            if ("applicationQuestions" not in payload and
                    payload.get("participationMode") != DIRECT_JOIN and "applicationQuestions" in previous):
                payload["applicationQuestions"] = previous["applicationQuestions"]
            # A Host that does not know the last date must not remove it silently.
            if "lastDate" not in payload and "lastDate" in previous and payload.get("kind") == "recurring":
                payload["lastDate"] = previous["lastDate"]
        config = self.draft(payload)
        if requires_application(config.to_dict()) and existing and any(
                key in existing for key in ("legacy", "legacyEventIds", "legacyRecurrence")):
            raise ValueError("Applications are not available for imported events.")
        if require_future and existing is None and config.kind == "once" and config.preview(self.clock())["nextOccurrence"] is None:
            raise ValueError("A new one-time event must start in the future.")
        if require_future and existing is None and config.lastDate and config.preview(self.clock())["nextOccurrence"] is None:
            raise ValueError("This event has no upcoming session. Choose a later last date.")
        def ids(value):
            return member_ids([part.strip() for part in value.split(",") if part.strip()] if isinstance(value, str) else value)
        members = ids(payload.get("members", existing["members"] if existing else []))
        owner = existing.get("ownerId") if existing else payload.get("ownerId")
        if owner:
            members = member_ids(sorted(set(members) | {owner}))
        if requires_application(config.to_dict()):
            if not owner:
                raise ValueError("Application events require a host.")
            prior_members = set(existing["members"]) if existing else {owner}
            if not application_acceptance and set(members) - prior_members:
                raise ValueError("New participants must apply.")
            if existing and not requires_application(existing["config"]):
                # Existing session participants are grandfathered, not silently
                # converted to permanent members or asked to apply again.
                if (existing["status"] == "deleted" or existing["config"]["kind"] != "once"
                        or EventConfig.parse(existing["config"]).first_instant() <= self.clock()
                        or config.first_instant() <= self.clock()):
                    raise ValueError("Enable applications only for a future one-time event.")
                if any(row["startAt"] == config.first_instant() and row["status"] != "scheduled"
                       for row in await self.occurrences(existing["id"])):
                    raise ValueError("Enable applications only for an upcoming scheduled session.")
        current_invitees = self.pending_invitee_ids(existing) if existing else []
        invited = sorted(set(ids(payload.get("invited", current_invitees))) - set(members))
        invitation_ttl = integer(
            payload.get("invitationTtlHours", (existing or {}).get("invitationTtlHours", DEFAULT_INVITATION_TTL_HOURS)),
            "Invitation expiry in hours", 1, MAX_INVITATION_TTL_HOURS)
        if existing and existing.get("legacyRecurrence") and any(config.to_dict()[key] != existing["config"][key]
                for key in SCHEDULE_FIELDS):
            if payload.get("convertLegacySchedule") is not True:
                raise ValueError("Explicitly confirm replacement of the legacy recurrence/end policy before changing its schedule.")
        if len(members) > config.maxPlayers:
            raise ValueError("Maximum players cannot be smaller than current membership.")
        if existing and any(len(row["participants"]) > config.maxPlayers for row in await self.occurrences(existing["id"])
                            if row["status"] in ("scheduled", "active")):
            raise ValueError("Maximum players cannot be smaller than existing occurrence participation.")
        independent_first = not existing or payload.get("convertLegacySchedule") is True or existing.get("independentFirst", False) or any(
            config.to_dict()[key] != existing["config"][key] for key in SCHEDULE_FIELDS)
        preview = config.preview(self.clock(), independent_first=independent_first)
        if existing and existing.get("legacyRecurrence") and payload.get("convertLegacySchedule") is not True:
            state = self.present(existing)
            preview.update({key: state[key] for key in ("firstOccurrence", "nextOccurrence", "upcomingOccurrences")})
        return {"config": config.to_dict(), "members": members, "invited": invited, "invitationTtlHours": invitation_ttl,
                **preview}

    @staticmethod
    def creation_fingerprint(validated):
        fingerprint_fields = {key: validated[key] for key in ("config", "members", "invited")}
        invitation_ttl = validated["invitationTtlHours"]
        if invitation_ttl != DEFAULT_INVITATION_TTL_HOURS:
            fingerprint_fields["invitationTtlHours"] = invitation_ttl
        return hashlib.sha256(json.dumps(fingerprint_fields,
            sort_keys=True, separators=(",", ":")).encode()).hexdigest()

    @staticmethod
    def enrollment_order(event, eligible, additions=()):
        """Keep known chronological order; legacy unknown order falls back to IDs."""
        eligible = set(eligible)
        previous = event.get("enrollmentOrder", ())
        return list(dict.fromkeys(user for user in
            [*previous, *additions, *sorted(eligible)] if user in eligible))

    @staticmethod
    def supplied_order(value):
        return [part.strip() for part in value.split(",") if part.strip()] if isinstance(value, str) else value

    async def create(self, payload, *, event_id=None, legacy_retry_payload=None, official=False, direct_invites=False):
        # Internal domain seam only. Public management calls never supply this
        # keyword; the future authorized Host/Skill contract must own that gate.
        if type(official) is not bool:
            raise ValueError("Invalid official event classification.")
        if official and not payload.get("ownerId"):
            raise ValueError("Official events require an assigned organizer.")
        supplied_id = event_id or payload.get("requestId")
        event_id = supplied_id or str(uuid.uuid4())
        existing = await self.storage.get(self.key(event_id)) if supplied_id is not None else None
        validated = await self.validate(payload, require_future=existing is None)
        fingerprint = self.creation_fingerprint(validated)
        if official:
            # Distinct idempotency namespace while preserving every old
            # member-event fingerprint and stable resource identity.
            fingerprint = hashlib.sha256(("official.v1:" + fingerprint).encode()).hexdigest()
        invitation_ttl = validated["invitationTtlHours"]
        now = self.clock()
        event = {"id": event_id, "revision": 1, "status": "active", "config": validated["config"],
                 "members": validated["members"], "invited": validated["invited"],
                 "invitationTtlHours": invitation_ttl,
                 "invitationExpiresAt": {user: now + invitation_ttl * 3600 for user in validated["invited"]},
                 "resourceKey": f"event:{event_id}", "chat": None, "createdAt": now,
                 "independentFirst": True, "createFingerprint": fingerprint}
        if payload.get("ownerId") is not None:
            event["ownerId"] = member_ids([payload["ownerId"]])[0]
            event["createdBy"] = event["ownerId"]
        if official:
            event["official"] = True
        if requires_application(event["config"]):
            event["applicationPolicyRevision"] = 1
            if event["config"]["visibility"] == "private":
                event["applicationInviteGenerations"] = dict.fromkeys(event["invited"], 1)
        order = ([event["ownerId"]] if event.get("ownerId") else []) + list(self.supplied_order(payload.get("members", [])))
        event["enrollmentOrder"] = self.enrollment_order(event, event["members"], order)
        revise_grants({}, event, issue=direct_invites)
        if existing or not await self.storage.compare_and_set(self.key(event_id), None, event):
            existing = existing or await self.get(event_id)
            if (supplied_id is not None
                    and (existing.get("official") is True) == official
                    and existing.get("createdBy", existing.get("ownerId")) == event.get("createdBy", event.get("ownerId"))):
                stored_fingerprint = existing.get("createFingerprint")
                if stored_fingerprint == fingerprint:
                    return self.present(existing)
                # Older actorless v1 creates fingerprinted the supplied roster
                # as members. Match it only for replay of an existing create.
                if not official and legacy_retry_payload is not None:
                    try:
                        legacy = await self.validate(legacy_retry_payload, require_future=False)
                    except ValueError:
                        pass
                    else:
                        if stored_fingerprint == self.creation_fingerprint(legacy):
                            return self.present(existing)
            raise ManagementConflictError("Event already exists.")
        return self.present(event)

    async def update(self, payload, *, accepting_invitee=None, application_acceptance=None, expected_event=None, direct_invites=False,
                     rejoining=()):
        before = await self.refresh_invitations(await self.get(payload["eventId"]))
        if expected_event is not None and before != expected_event:
            raise ManagementConflictError("Event changed. Reopen applications.")
        if before["status"] == "deleted":
            raise ValueError("Deleted events cannot be edited.")
        if type(payload.get("revision")) is not int or payload["revision"] != before["revision"]:
            raise ManagementConflictError("Reload before editing this event.")
        roster_key = "roster.v2:" + before["id"]
        roster = await self.storage.get(roster_key)
        # Preserve the ordinary editor/invitation validation call. Only the
        # internal, transaction-bound application approval needs the exception.
        if application_acceptance is None:
            validated = await self.validate(payload)
        else:
            validated = await self.validate(payload, application_acceptance=True)
        invitation_ttl = validated["invitationTtlHours"]
        prior_expiries = before.get("invitationExpiresAt", {})
        expiry = self.clock() + invitation_ttl * 3600
        after = {**before, "revision": before["revision"] + 1,
                 "config": validated["config"], "members": validated["members"], "invited": validated["invited"],
                 "invitationTtlHours": invitation_ttl,
                 "invitationExpiresAt": {user: prior_expiries.get(user, expiry) for user in validated["invited"]}}
        if (requires_application(after["config"]) or "applicationPolicyRevision" in before) and (
                terms(after["config"]) != terms(before["config"])):
            after["applicationPolicyRevision"] = after["revision"]
        if requires_application(after["config"]) and after["config"]["visibility"] == "private":
            prior_generations = before.get("applicationInviteGenerations", {})
            # Keep the generation for retained invitations. A revoked/expired
            # invitation reissued in the same second must still be a new grant.
            after["applicationInviteGenerations"] = {
                user: prior_generations.get(user, after["revision"]) for user in validated["invited"]}
        else:
            after.pop("applicationInviteGenerations", None)
        changed_schedule = payload.get("convertLegacySchedule") is True or any(
            after["config"][key] != before["config"][key] for key in SCHEDULE_FIELDS)
        if changed_schedule:
            after["independentFirst"] = True
        if payload.get("convertLegacySchedule") is True:
            after.pop("legacyRecurrence", None)
        lock_key = "effect.v1:" + before["id"]
        checks = {self.key(before["id"]): before, lock_key: None, roster_key: roster}
        writes = {self.key(before["id"]): after, **self.change_record(before)}
        added = set(after["members"]) - set(before["members"])
        removed = set(before["members"]) - set(after["members"])
        applicant = None
        if application_acceptance is not None:
            app_key, app_before, app_after = application_acceptance
            applicant = app_before["memberId"]
            if (not requires_application(after["config"]) or before["status"] != "active"
                    or before.get("ownerId") != app_after["decidedBy"]
                    or before.get("applicationPolicyRevision") != app_before["policyRevision"]
                    or app_before["status"] != "pending" or app_after["status"] != "accepted"
                    or added != {applicant} or removed
                    or EventConfig.parse(after["config"]).first_instant() <= self.clock()):
                raise ManagementConflictError("The application or event changed. Reopen applications.")
            checks[app_key] = app_before
            writes[app_key] = app_after
        elif requires_application(after["config"]) and added:
            raise ValueError("New participants must apply.")
        prior_eligible = set(before["members"]) | set(before.get("enrollmentOrder", ()))
        prior_eligible.update(user for row in await self.occurrences(before["id"])
                              if row["status"] in ("scheduled", "active") for user in row["participants"])
        prior_order = self.enrollment_order(before, prior_eligible)
        after["enrollmentOrder"] = self.enrollment_order({"enrollmentOrder": prior_order},
            (prior_eligible - removed) | set(after["members"]),
            self.supplied_order(payload.get("members", after["members"])))
        if removed or before.get("revokedAccess"):
            after["revokedAccess"] = sorted((set(before.get("revokedAccess", ())) | removed) - set(after["members"]))
        revise_grants(before, after, issue=direct_invites)
        if added or removed or changed_schedule:
            for row in await self.occurrences(before["id"]):
                dormant = row["status"] == "cancelled" and row.get("cancellationReason") == "schedule_changed"
                if applicant is not None and row["startAt"] == EventConfig.parse(after["config"]).first_instant() and not (
                        row["status"] == "scheduled" and row["startAt"] > self.clock()):
                    raise ValueError("This event is no longer accepting applications.")
                if (row["status"] != "scheduled" and not dormant) or row["startAt"] <= self.clock():
                    continue
                exceptions = set(row.get("optOut", ()))
                # Leaving permanently opted these members out of the known sessions;
                # their own new Join, or a direct add by the host, takes that back.
                returned = set(rejoining) & added & exceptions
                exceptions -= returned
                exceptions.update(str(item["user_id"]) for item in row.get("legacyMembers", ()) if item.get("status") == "excluded")
                if applicant is not None:
                    exceptions.discard(applicant)
                participants = (set(row["participants"]) - removed) | (added - exceptions)
                if changed_schedule:
                    scheduled = row["startAt"] in self.schedule(after, after=row["startAt"] - 1, through=row["startAt"])
                else:
                    scheduled = not dormant
                if scheduled and len(participants) > after["config"]["maxPlayers"]:
                    raise ValueError("A future session is full. Raise the player limit or free a slot before adding members.")
                updated = {**row, "participants": sorted(participants)}
                if applicant is not None and applicant in row.get("optOut", ()):
                    updated["optOut"] = sorted(set(row["optOut"]) - {applicant})
                if returned:
                    updated["optOut"] = sorted(set(updated["optOut"]) - returned)
                if scheduled:
                    updated["status"] = "scheduled"
                    updated["configSnapshot"] = after["config"]
                    updated.pop("cancellationReason", None)
                else:
                    updated.update(status="cancelled", cancellationReason="schedule_changed")
                if updated == row:
                    continue
                key = "occurrence.v2:" + row["id"]
                checks[key] = row
                writes[key] = {**updated, "revision": row["revision"] + 1}
        if applicant is not None and EventConfig.parse(after["config"]).first_instant() <= self.clock():
            raise ValueError("This event is no longer accepting applications.")
        if accepting_invitee is not None and accepting_invitee not in self.pending_invitee_ids(before):
            raise ManagementConflictError("The invitation expired. Reopen your invitations.")
        if not await self.storage.transact(checks=checks, writes=writes):
            raise ManagementConflictError("Concurrent event edit; reload.")
        return self.present(after)

    async def reassign_official(self, event_id, *, revision, organizer_id):
        """Internal domain transition; caller must separately prove authority.

        A reviewed organizer must already be a permanent member; assignment
        must never implicitly admit an applicant or expose a private event.
        No management contract calls this seam until trusted authorization
        is reviewed. Keep ownership, membership and application semantics in
        the existing event model.
        """
        before = await self.get(event_id)
        organizer = member_ids([organizer_id])[0]
        if before.get("official") is not True or before["status"] == "deleted":
            raise ValueError("Only a nondeleted official event may be reassigned.")
        if type(revision) is not int or revision != before["revision"]:
            raise ManagementConflictError("Event changed. Review organizer assignment again.")
        if organizer not in before["members"]:
            raise ValueError("The reviewed organizer must already be an event member.")
        if organizer in before.get("revokedAccess", ()):
            raise ValueError("The reviewed organizer has revoked access.")
        if organizer == before.get("ownerId"):
            return self.present(before)
        roster_key = "roster.v2:" + event_id
        roster = await self.storage.get(roster_key)
        after = {**before, "ownerId": organizer, "revision": before["revision"] + 1}
        # Preserve original request identity for old creation retries.
        after.setdefault("createdBy", before["ownerId"])
        if not await self.storage.transact(
                checks={self.key(event_id): before, "effect.v1:" + event_id: None, roster_key: roster},
                writes={self.key(event_id): after, **self.change_record(before)}):
            raise ManagementConflictError("Concurrent event change; review organizer assignment again.")
        return self.present(after)

    async def set_status(self, event_id, revision, status, *, retire_native=False):
        if status not in ("active", "paused", "deleted"):
            raise ValueError("Invalid event state.")
        before = await self.get(event_id)
        if type(revision) is not int or revision != before["revision"]:
            raise ManagementConflictError("Reload before changing this event.")
        if before["status"] == "deleted":
            raise ValueError("Deleted events are retained for history.")
        after = {**before, "status": status, "revision": revision + 1}
        checks = {self.key(event_id): before, "effect.v1:" + event_id: None}
        writes = {self.key(event_id): after}
        if status == "deleted":
            # Imported areas were not created by this Skill and are not
            # authorized for automatic destructive cleanup.
            imported = any(key in before for key in ("legacy", "legacyEventIds", "legacyRecurrence"))
            if retire_native:
                after.update(deletionReason="manual_delete_legacy" if imported else "manual_delete")
            after.update(invited=[], invitationExpiresAt={})
            after.pop("applicationInviteGenerations", None)
            prune_grants(after)
            roster_key = "roster.v2:" + event_id
            checks[roster_key] = await self.storage.get(roster_key)
            for row in await self.occurrences(event_id):
                if row["status"] in ("scheduled", "active"):
                    key = "occurrence.v2:" + row["id"]
                    checks[key] = row
                    writes[key] = {**row, "status": "cancelled", "revision": row["revision"] + 1}
        if not await self.storage.transact(checks=checks, writes=writes):
            raise ManagementConflictError("Concurrent event edit; reload.")
        return self.present(after)

    @staticmethod
    def retained_native_area(event):
        return (event["status"] == "deleted" and not event.get("areaRetired")
                and bool(event.get("chat"))
                and event.get("deletionReason") is None
                and not any(key in event for key in ("legacy", "legacyEventIds", "legacyRecurrence")))

    async def request_retained_area_cleanup(self, event_id, revision):
        """Trusted Host admin request; no guessed Discord channel identities."""
        before = await self.get(event_id)
        if type(revision) is not int or revision != before["revision"]:
            raise ManagementConflictError("Reload the cleanup review.")
        if not self.retained_native_area(before):
            raise ValueError("This event is not eligible for native retained-area cleanup.")
        if any(row["status"] in ("scheduled", "active") for row in await self.occurrences(event_id)):
            raise ValueError("Open sessions require lifecycle reconciliation before cleanup.")
        after = {**before, "deletionReason": "manual_delete", "invited": [],
                 "invitationExpiresAt": {}, "revision": revision + 1}
        after.pop("applicationInviteGenerations", None)
        prune_grants(after)
        if not await self.storage.transact(
                checks={self.key(event_id): before, "effect.v1:" + event_id: None},
                writes={self.key(event_id): after, **self.change_record(before)}):
            raise ManagementConflictError("Event changed before cleanup; reload.")
        return self.present(after)

    async def expire_finished_once(self, event_id):
        """Close an event 72 hours after its final scheduled end; keep history."""
        event = await self.get(event_id)
        config = EventConfig.parse(event["config"])
        if event["status"] == "deleted" or config.last_instant() is None:
            return event
        roster_key = "roster.v2:" + event_id
        roster = await self.storage.get(roster_key)
        rows = await self.occurrences(event_id)
        # Match the saved schedule, excluding replaced/cancelled former dates.
        stamp = config.last_instant()
        if event.get("legacyRecurrence"):
            stamp += int(event["legacyRecurrence"]["firstStartAt"]) % 60
        relevant = [row for row in rows if row["startAt"] == stamp
                    and row.get("cancellationReason") != "schedule_changed"]
        end = stamp + config.durationMinutes * 60
        if relevant:
            end = max(row["startAt"] + row.get("configSnapshot", event["config"])["durationMinutes"] * 60
                      for row in relevant)
        if self.clock() < end + COMPLETED_EVENT_RETENTION_SECONDS:
            return event
        # The lifecycle scheduler transitions overdue rows first. Never retire
        # an area while an occurrence is still in an open lifecycle state.
        if any(row["status"] in ("scheduled", "active") for row in rows):
            return event
        after = {**event, "status": "deleted", "deletionReason": "retention_expired",
                 "revision": event["revision"] + 1, "invited": [], "invitationExpiresAt": {}}
        after.pop("applicationInviteGenerations", None)
        prune_grants(after)
        checks = {self.key(event_id): event, "effect.v1:" + event_id: None, roster_key: roster}
        checks.update({"occurrence.v2:" + row["id"]: row for row in rows})
        if not await self.storage.transact(checks=checks,
                writes={self.key(event_id): after, **self.change_record(event)}):
            raise ManagementConflictError("Event changed before scheduled cleanup; retry.")
        return after

    async def join_voice(self, event_id, resources, *, actor, start_at, event_revision, occurrence_revision):
        """Use the existing per-event effect claim, not a second resource registry."""
        event = await self.get(event_id)
        now = self.clock()
        row = join_candidate(event, self.current_session(event, await self.occurrences(event_id), now),
                             actor, start_at, event_revision, occurrence_revision)
        event_key, row_key = self.key(event_id), "occurrence.v2:" + row["id"]
        lock_key = "effect.v1:" + event_id
        token = {"token": str(uuid.uuid4()), "startedAt": now}
        if not await self.storage.transact(checks={event_key: event, row_key: row, lock_key: None},
                                           writes={lock_key: token}):
            raise ManagementConflictError("Event synchronization is in progress; retry.")
        try:
            now = self.clock()
            if await self.storage.get(event_voice.state_key(event_id)) is not None:
                raise ManagementConflictError("Use the updated event voice controls.")
            # Recheck elapsed time after acquiring the claim. Ordinary writes,
            # scheduler transitions and resource reconciliation share this lock.
            join_candidate(event, self.current_session(event, await self.occurrences(event_id), now),
                           actor, start_at, event_revision, occurrence_revision)
            key = "voice:" + row["id"]
            voice = await resources.ensure_voice(key=key, name=event["config"]["name"],
                                                 member_ids=voice_members(event, row))
            if not valid_voice(voice, key):
                raise ValueError("Host could not verify the event voice resource.")
            after = {**row, "voice": dict(voice), "voiceJoinGraceUntil": initial_grace(self.clock())}
            if not await self.storage.transact(checks={event_key: event, row_key: row, lock_key: token},
                                               writes={row_key: after}):
                raise ManagementConflictError("Event changed during voice synchronization.")
            if self.current_session(event, [row], self.clock()) is None:
                raise ValueError("This event session has ended.")
            return {"eventId": event_id, "startAt": row["startAt"], "channelId": voice["channelId"],
                    "resourceKey": key, "joinGraceUntil": after["voiceJoinGraceUntil"]}
        finally:
            await self.storage.transact(checks={lock_key: token}, writes={lock_key: None})

    async def reconcile(self, event_id, resources):
        await self.materialize(event_id)
        event = await self.get(event_id)
        lock_key = "effect.v1:" + event_id
        token = {"token": str(uuid.uuid4()), "startedAt": self.clock()}
        if not await self.storage.transact(checks={self.key(event_id): event, lock_key: None}, writes={lock_key: token}):
            raise ManagementConflictError("Event synchronization is in progress; retry.")
        try:
            config = EventConfig.parse(event["config"])
            occurrences = await self.occurrences(event_id)
            await event_voice.reconcile(self, event, occurrences, resources, lock_key, token)
            for row in occurrences:
                if not row.get("voice"):
                    continue
                key = "voice:" + row["id"]
                terminal = (row["status"] in ("completed", "cancelled") or event["status"] == "deleted"
                            or not config.voiceEnabled)
                # Existing Host retire port must return False for occupied,
                # unknown or legacy-owned resources. The companion Host adds
                # continuous empty-observation/rejoin protection.
                grace = row.get("voiceJoinGraceUntil", 0)
                if terminal or self.clock() >= grace:
                    if await resources.retire_voice(key=key):
                        after = {**row, "voice": None}
                        after.pop("voiceJoinGraceUntil", None)
                        row_key = "occurrence.v2:" + row["id"]
                        if not await self.storage.transact(checks={lock_key: token, row_key: row},
                                                           writes={row_key: after}):
                            raise ManagementConflictError("Voice changed during cleanup.")
                        continue
                # Existing occupied rooms retain their identity. Reconcile
                # current ACLs using the same port; the Host companion must
                # fail closed for a lost existing channel during this refresh.
                if not terminal and row["status"] in ("scheduled", "active"):
                    voice = await resources.ensure_voice(key=key, name=config.name,
                                                         member_ids=voice_members(event, row))
                    if not valid_voice(voice, key) or voice["channelId"] != row["voice"].get("channelId"):
                        raise ValueError("Existing event voice identity changed; Host review required.")
            if event["status"] == "deleted" and event.get("deletionReason") in ("empty_event", "retention_expired", "manual_delete"):
                if event.get("areaRetired"):
                    return event
                retire = getattr(resources, "retire_area", None)
                if not callable(retire):
                    raise ValueError("Host managed event-area retirement is unavailable; synchronization pending.")
                if not await retire(key=event["resourceKey"]):
                    raise ValueError("Event area retirement requires Host review.")
                after = {**event, "chat": None, "areaRetired": True}
                if not await self.storage.transact(checks={self.key(event_id): event, lock_key: token},
                                                   writes={self.key(event_id): after}):
                    raise ManagementConflictError("Event changed during area retirement.")
                return after
            if event["status"] == "deleted" and not event.get("chat"):
                return event
            occurrences = await self.occurrences(event_id)
            now = self.clock()
            current = self.current_session(event, occurrences, now)
            allowed = set(event["members"]) | ({event["ownerId"]} if event.get("ownerId") else set())
            if current:
                allowed.update(set(current["participants"]) - set(event.get("revokedAccess", ())))
            grants = chat_grants(event, now) if current else {}
            allowed.update(grants)
            preview = self.present(event, occurrences=occurrences)
            text = f"**{config.name}**\n"
            if config.game:
                text += f"Game: {config.game}\n"
            if config.description:
                text += config.description[:3000] + "\n"
            if preview["firstOccurrence"] is not None:
                text += f"First event: <t:{preview['firstOccurrence']}:F>\n"
            text += f"{preview['summary']}\n{event['status'].title()} · {config.visibility.title()}\n"
            text += f"{len(event['members'])} event members"
            if current:
                text += f"\nSession: <t:{current['startAt']}:F> · {len(current['participants'])}/{config.maxPlayers} registered"
            area = event.get("chat")
            if config.chatEnabled or area:
                area = await resources.ensure_area(key=event["resourceKey"], name=config.name,
                    visibility=config.visibility, member_ids=tuple(sorted(int(value) for value in allowed)),
                    chat_enabled=config.chatEnabled and event["status"] != "deleted", overview=text[:4000])
            if area is None:
                return event
            after = {**event, "chat": dict(area)}
            if "directInviteGenerations" in event or "directInviteSynced" in event:
                after["directInviteSynced"] = grants if area.get("resourceKey") == event["resourceKey"] else {}
            if not await self.storage.transact(checks={self.key(event_id): event, lock_key: token}, writes={self.key(event_id): after}):
                raise ManagementConflictError("Event changed during synchronization.")
            return after
        finally:
            # A process crash leaves a visible durable effect claim. The Host
            # recovery operation must verify no old worker remains before clearing.
            await self.storage.transact(checks={lock_key: token}, writes={lock_key: None})

    async def history(self, event_id):
        event = await self.get(event_id)
        changes = list(event.get("changes", []))
        async for key in self.keys("change.v2:" + event_id + ":"):
            changes.append(await self.storage.get(key))
        return {"occurrences": await self.occurrences(event_id), "changes": changes}

    async def occurrences(self, event_id):
        await self.get(event_id)
        result = []
        async for key in self.keys(f"occurrence.v2:{event_id}:"):
            row = await self.storage.get(key)
            if row:
                result.append(row)
        return sorted(result, key=lambda item: item["startAt"])

    async def materialize(self, event_id, *, now=None, horizon_days=28):
        if type(horizon_days) is not int or not 1 <= horizon_days <= 90:
            raise ValueError("Horizon must be between 1 and 90 days.")
        now = self.clock() if now is None else now
        event = await self.get(event_id)
        if event["status"] != "active":
            return []
        config = EventConfig.parse(event["config"])
        owner = {event["ownerId"]} if event.get("ownerId") else set()
        enrolled = sorted(owner) + sorted(set(event["members"]) - owner)
        times = self.schedule(event, after=now, through=now + horizon_days * 86400)
        created = []
        roster_key = "roster.v2:" + event_id
        for stamp in times:
            roster = await self.storage.get(roster_key)
            row = {"id": f"{event_id}:{stamp}", "eventId": event_id, "startAt": stamp,
                   "status": "scheduled", "participants": sorted(enrolled[:config.maxPlayers]), "enrollmentPolicy": 1,
                   "attendance": [], "voice": None, "revision": 1, "configSnapshot": config.to_dict()}
            if await self.storage.transact(checks={self.key(event_id): event, "effect.v1:" + event_id: None,
                    roster_key: roster, "occurrence.v2:" + row["id"]: None},
                    writes={"occurrence.v2:" + row["id"]: row, roster_key: {"revision": str(uuid.uuid4())}}):
                created.append(row)
            else:
                key = "occurrence.v2:" + row["id"]
                existing = await self.storage.get(key)
                if existing and (existing["status"] == "scheduled" or
                        (existing["status"] == "cancelled" and existing.get("cancellationReason") == "schedule_changed")):
                    after = {**existing, "status": "scheduled", "configSnapshot": config.to_dict()}
                    after.pop("cancellationReason", None)
                    if (existing["revision"] == 1 and not existing.get("enrollmentPolicy")
                            and not existing.get("legacy") and existing["status"] == "scheduled"):
                        participants = set(existing["participants"]) | set(enrolled)
                        if len(participants) <= config.maxPlayers:
                            after.update(participants=sorted(participants), enrollmentPolicy=1)
                    if after != existing:
                        after["revision"] += 1
                        await self.storage.transact(checks={self.key(event_id): event, "effect.v1:" + event_id: None,
                            roster_key: roster, key: existing}, writes={key: after, roster_key: {"revision": str(uuid.uuid4())}})
        # Historical/completed rows remain immutable. Removed future slots are
        # cancelled, never deleted, so attendance and participation remain intact.
        for row in await self.occurrences(event_id):
            if row["status"] == "scheduled" and now < row["startAt"] <= now + horizon_days * 86400 and row["startAt"] not in times:
                key = "occurrence.v2:" + row["id"]
                await self.storage.transact(checks={self.key(event_id): event, "effect.v1:" + event_id: None, key: row},
                    writes={key: {**row, "status": "cancelled", "cancellationReason": "schedule_changed", "revision": row["revision"] + 1}})
        return created

    def schedule(self, event, *, after, through):
        config = EventConfig.parse(event["config"])
        legacy = event.get("legacyRecurrence")
        seconds = int(legacy["firstStartAt"]) % 60 if legacy else 0
        times = [stamp + seconds for stamp in config.occurrences(after=after - seconds, through=through - seconds,
            independent_first=not legacy and event.get("independentFirst", False))]
        if not legacy:
            return times
        anchor = datetime.fromtimestamp(legacy["firstStartAt"], ZoneInfo(config.timezone)).date()
        weekdays = legacy["weekdays"]
        result = []
        for stamp in times:
            if legacy.get("untilAt") is not None and stamp > legacy["untilAt"]:
                continue
            day = datetime.fromtimestamp(stamp, ZoneInfo(config.timezone)).date()
            distance = (day - anchor).days
            full, remainder = divmod(distance + 1, 7)
            count = full * len(weekdays) + sum((anchor + timedelta(days=offset)).weekday() in weekdays for offset in range(remainder))
            if legacy.get("occurrenceLimit") is None or count <= legacy["occurrenceLimit"]:
                result.append(stamp)
        return result

    def revise_participation(self, event, before, members, revision):
        members = member_ids(members)
        if before is None or before["status"] not in ("scheduled", "active"):
            raise ValueError("Occurrence is unavailable.")
        if type(revision) is not int or revision != before["revision"]:
            raise ManagementConflictError("Occurrence membership changed.")
        if len(members) > event["config"]["maxPlayers"]:
            raise ValueError("This session is full.")
        if requires_application(event["config"]) and set(members) - set(before["participants"]) - set(event["members"]):
            raise PermissionError("Apply for this event before joining.")
        if event["status"] != "active" and not (event["status"] == "paused" and set(members) <= set(before["participants"])):
            raise ValueError("This event is currently paused. Ask the host to resume it.")
        excluded = {str(row["user_id"]) for row in before.get("legacyMembers", []) if row.get("status") == "excluded"}
        if (set(members) - set(before["participants"]) - set(event["members"])) & excluded:
            raise ValueError("A removed legacy participant must accept a new invitation before joining.")
        if members == before["participants"]:
            return before
        opt_out = (set(before.get("optOut", ())) | (set(before["participants"]) - set(members))) - set(members)
        return {**before, "participants": members, "optOut": sorted(opt_out), "revision": revision + 1}

    async def participate(self, event_id, start_at, members, *, revision, expected_event=None, restore_actor=None):
        event = await self.get(event_id)
        if expected_event is not None and event != expected_event:
            raise ManagementConflictError("The event changed. Try again.")
        key = f"occurrence.v2:{event_id}:{int(start_at)}"
        roster_key = "roster.v2:" + event_id
        roster = await self.storage.get(roster_key)
        before = await self.storage.get(key)
        after = self.revise_participation(event, before, members, revision)
        if after == before:
            return before
        writes = {key: after, roster_key: {"revision": str(uuid.uuid4())}}
        added = set(after["participants"]) - set(before["participants"])
        if added:
            known = set(event["members"]) | set(event.get("enrollmentOrder", ()))
            known.update(user for row in await self.occurrences(event_id)
                         if row["status"] in ("scheduled", "active") for user in row["participants"])
            order = self.enrollment_order(event, known)
            ordered = self.enrollment_order({"enrollmentOrder": order}, known | added,
                                             [user for user in members if user in added])
            changed = {**event, "enrollmentOrder": ordered}
            if restore_actor in added and event["config"]["visibility"] == "public":
                changed["revokedAccess"] = sorted(set(event.get("revokedAccess", ())) - {restore_actor})
            writes[self.key(event_id)] = changed
        if not await self.storage.transact(checks={self.key(event_id): event, "effect.v1:" + event_id: None,
                roster_key: roster, key: before}, writes=writes):
            raise ManagementConflictError("Occurrence membership changed.")
        return after

    async def attendance_plan(self, event_id, actor, *, days=14, manager=False):
        if type(days) is not int or days not in ATTENDANCE_WINDOWS:
            raise ValueError("Choose two or four weeks.")
        event = await self.get(event_id)
        permanent = actor in event["members"] or actor == event.get("ownerId")
        if not permanent and not manager and event["config"]["visibility"] != "public":
            raise PermissionError("You don't have access to this event.")
        await self.materialize(event_id)
        now = self.clock()
        limit = now + days * 86400
        rows = [row for row in await self.occurrences(event_id) if now <= row["startAt"] <= limit
                and row.get("cancellationReason") != "schedule_changed"]
        return {"name": event["config"]["name"], "timezone": event["config"]["timezone"], "windowStartAt": now,
                "revision": event["revision"], "status": event["status"], "canEdit": permanent and event["status"] != "deleted",
                "sessions": [{"startAt": row["startAt"], "revision": row["revision"], "status": row["status"],
                              "attending": actor in row["participants"], "capacity": event["config"]["maxPlayers"],
                              "participants": row["participants"]} for row in rows]}

    async def save_attendance(self, event_id, actor, *, revision, changes):
        if not isinstance(changes, list) or not 1 <= len(changes) <= 29:
            raise ValueError("Select between one and 29 sessions.")
        event = await self.get(event_id)
        if actor not in event["members"] and actor != event.get("ownerId"):
            raise PermissionError("Only event members can plan their attendance.")
        if event["status"] == "deleted" or type(revision) is not int or revision != event["revision"]:
            raise ManagementConflictError("The event changed. Reopen My Attendance.")
        roster_key = "roster.v2:" + event_id
        checks = {self.key(event_id): event, "effect.v1:" + event_id: None, roster_key: await self.storage.get(roster_key)}
        writes = {}
        now = self.clock()
        for change in changes:
            if not isinstance(change, dict) or set(change) != {"startAt", "revision", "attending"}:
                raise ValueError("Invalid attendance change.")
            stamp, attending = change["startAt"], change["attending"]
            if type(stamp) is not int or type(attending) is not bool or not now <= stamp <= now + 28 * 86400:
                raise ValueError("Choose a scheduled session in the next four weeks.")
            key = f"occurrence.v2:{event_id}:{stamp}"
            if key in checks:
                raise ValueError("Each session can only be changed once.")
            before = checks[key] = await self.storage.get(key)
            if not before or before["status"] != "scheduled":
                raise ManagementConflictError("A session changed. Reopen My Attendance.")
            participants = set(before["participants"])
            participants = participants | {actor} if attending else participants - {actor}
            after = self.revise_participation(event, before, sorted(participants), change["revision"])
            if after != before:
                writes[key] = after
        if writes:
            writes[roster_key] = {"revision": str(uuid.uuid4())}
        if not await self.storage.transact(checks=checks, writes=writes):
            raise ManagementConflictError("Attendance changed. Reopen My Attendance.")
        return {"updated": sum(key != roster_key for key in writes), "synchronizationPending": bool(writes)}

    def change_record(self, event):
        revision = event["revision"]
        return {f"change.v2:{event['id']}:{revision}": {
            "revision": revision, "config": event["config"], "members": event["members"],
            "invited": event["invited"], "ownerId": event.get("ownerId"), "at": self.clock()}}

    def pending_invitee_ids(self, event, *, now=None):
        if event["status"] == "deleted":
            return []
        now = self.clock() if now is None else now
        expiries = event.get("invitationExpiresAt", {})
        return sorted(user for user in set(event["invited"]) - set(event["members"])
                      if user not in expiries or now < expiries[user])

    async def refresh_invitations(self, event):
        if event["status"] == "deleted" or not event["invited"]:
            return event
        now = self.clock()
        pending = self.pending_invitee_ids(event, now=now)
        existing = event.get("invitationExpiresAt", {})
        grace_expiry = now + event.get("invitationTtlHours", DEFAULT_INVITATION_TTL_HOURS) * 3600
        expiries = {user: existing.get(user, grace_expiry) for user in pending}
        if pending == event["invited"] and expiries == existing:
            return event
        key = self.key(event["id"])
        after = {**event, "invited": pending, "invitationExpiresAt": expiries}
        if "applicationInviteGenerations" in event:
            after["applicationInviteGenerations"] = {
                user: generation for user, generation in event["applicationInviteGenerations"].items() if user in pending}
        prune_grants(after)
        writes = {key: after}
        if pending != event["invited"]:
            after["revision"] += 1
            writes.update(self.change_record(event))
        if not await self.storage.transact(checks={key: event, "effect.v1:" + event["id"]: None}, writes=writes):
            raise ManagementConflictError("Invitations changed. Reopen your invitations.")
        return after

    async def pending_invitations(self, actor):
        invitations = []
        async for key in self.keys("event.v2:"):
            event = await self.storage.get(key)
            if event and actor in self.pending_invitee_ids(event):
                event = await self.refresh_invitations(event)
                if actor in self.pending_invitee_ids(event):
                    row = {"eventId": event["id"], "name": event["config"]["name"],
                           "revision": event["revision"]}
                    if requires_application(event["config"]):
                        row["participationMode"] = event["config"]["participationMode"]
                    invitations.append(row)
        return invitations

    async def respond_to_invitation(self, event_id, actor, *, revision, accept):
        if type(accept) is not bool:
            raise ValueError("Choose Accept or Decline.")
        event = await self.get(event_id)
        if actor not in self.pending_invitee_ids(event):
            return {"state": "resolved", "synchronizationPending": False}
        event = await self.refresh_invitations(event)
        if actor not in self.pending_invitee_ids(event):
            return {"state": "resolved", "synchronizationPending": False}
        if type(revision) is not int or revision != event["revision"]:
            raise ManagementConflictError("The invitation changed. Reopen your invitations.")
        if accept and requires_application(event["config"]):
            raise ValueError("This event requires an application. Open the event to apply.")
        await self.update({**event["config"], "eventId": event_id, "revision": revision,
            "members": event["members"] + ([actor] if accept else []),
            "invited": [user for user in self.pending_invitee_ids(event) if user != actor]},
            accepting_invitee=actor if accept else None)
        return {"state": "accepted" if accept else "declined",
                "synchronizationPending": accept or actor in event.get("directInviteGenerations", {})}

    async def leave_event(self, event, actor, *, revision=None, start_at=None):
        event_id = event["id"]
        if revision is not None and (type(revision) is not int or revision != event["revision"]):
            raise ManagementConflictError("Membership changed. Reopen event controls.")
        roster_key = "roster.v2:" + event_id
        roster = await self.storage.get(roster_key)
        rows = await self.occurrences(event_id)
        now = self.clock()
        open_rows = [row for row in rows if row["status"] in ("scheduled", "active")
                     and row["startAt"] + row.get("configSnapshot", event["config"])["durationMinutes"] * 60 > now]
        owner = event.get("ownerId")
        members = set(event["members"])
        if owner:
            members.add(owner)
        eligible = members | ({user for row in open_rows for user in row["participants"]}
                              - set(event.get("revokedAccess", ())))
        if actor not in eligible:
            return "You're not an event member."
        if event["config"]["kind"] == "once":
            if start_at is not None and not any(row["startAt"] == start_at for row in open_rows):
                raise ManagementConflictError("This session changed. Reopen event controls.")
            if not open_rows and EventConfig.parse(event["config"]).first_instant() <= now:
                raise ValueError("There is no upcoming session for this event.")
        remaining = eligible - {actor}
        if event.get("official") is True and owner == actor and remaining:
            # The normal chronological handover would give an ordinary member
            # official authority. Require reviewed reassignment first.
            raise ValueError("Assign another authorized organizer before leaving this official event.")
        order = self.enrollment_order(event, remaining)
        members.discard(actor)
        new_owner = order[0] if owner == actor and order else owner
        if owner == actor and not order:
            new_owner = None
        if new_owner:
            members.add(new_owner)
        after = {**event, "revision": event["revision"] + 1,
                 "members": sorted(members), "enrollmentOrder": order,
                 "revokedAccess": sorted(set(event.get("revokedAccess", ())) | {actor})}
        if owner:
            after.setdefault("createdBy", owner)
        if new_owner:
            after["ownerId"] = new_owner
        else:
            after.pop("ownerId", None)
        if not remaining:
            after.update(status="deleted", deletionReason="empty_event", invited=[], invitationExpiresAt={})
            after.pop("applicationInviteGenerations", None)
        prune_grants(after)
        checks = {self.key(event_id): event, "effect.v1:" + event_id: None, roster_key: roster}
        writes = {self.key(event_id): after, roster_key: {"revision": str(uuid.uuid4())}, **self.change_record(event)}
        for row in rows:
            if row["status"] not in ("scheduled", "active") and not (
                    row["status"] == "cancelled" and row.get("cancellationReason") == "schedule_changed"):
                continue
            updated = {**row, "participants": [user for user in row["participants"] if user != actor],
                       "optOut": sorted(set(row.get("optOut", ())) | {actor})}
            if not remaining:
                updated.update(status="cancelled", cancellationReason="empty_event")
            if updated != row:
                key = "occurrence.v2:" + row["id"]
                checks[key] = row
                writes[key] = {**updated, "revision": row["revision"] + 1}
        if not await self.storage.transact(checks=checks, writes=writes):
            raise ManagementConflictError("Event membership changed. Reopen event controls.")
        if not remaining:
            return "You left the event. The empty event has ended."
        if owner == actor:
            return "You left the event. Hosting was transferred."
        return "You left the event and its future sessions."

    @staticmethod
    def joins_series(event, actor):
        """Join makes a permanent member: public, recurring, direct join, not yet a member."""
        config = event["config"]
        return (event["status"] == "active" and config["kind"] != "once" and config["visibility"] == "public"
                and not requires_application(config) and actor not in event["members"]
                and actor != event.get("ownerId"))

    async def attendance_action(self, event_id, actor, action, *, start_at=None, revision=None):
        actor = member_ids([actor])[0]
        event = await self.get(event_id)
        access = set(event["members"]) | {event.get("ownerId")}
        rows = await self.occurrences(event_id)
        visible = (event["config"]["visibility"] == "public" or actor in access or any(
            row["status"] in ("scheduled", "active") and actor in row["participants"]
            and actor not in event.get("revokedAccess", ()) for row in rows))
        if not visible:
            raise PermissionError("You don't have access to this event.")
        if event["status"] == "deleted":
            raise ValueError("This event has ended.")
        if action == "leave-series" or (action == "leave" and event["config"]["kind"] == "once"):
            await self.materialize(event_id)
            return await self.leave_event(await self.get(event_id), actor, revision=revision, start_at=start_at)
        if action not in ("join", "leave"):
            raise ValueError("Unknown attendance action.")
        if action == "join" and event["status"] == "paused":
            raise ValueError("This event is currently paused. Ask the host to resume it.")
        await self.materialize(event_id)
        if action == "join" and self.joins_series(event, actor):
            # Owner 2026-12-22: one Join on a public recurring event registers
            # for every session; Leave skips one, Leave Event Permanently ends it.
            event = await self.refresh_invitations(await self.get(event_id))
            if len(set(event["members"]) | {event.get("ownerId")} - {None}) >= event["config"]["maxPlayers"]:
                raise ValueError("This event is full.")
            try:
                await self.update({**event["config"], "eventId": event_id, "revision": event["revision"],
                    "members": event["members"] + [actor],
                    "invited": [user for user in self.pending_invitee_ids(event) if user != actor]},
                    rejoining=(actor,))
            except ValueError as error:
                if "full" in str(error):
                    raise ValueError("An upcoming session is full. Try again later.") from error
                raise
            return "You joined all upcoming sessions. Use Leave to skip one session."
        now = self.clock()
        rows = [row for row in await self.occurrences(event_id)
                if row["status"] in ("scheduled", "active")
                and (start_at is None or row["startAt"] == start_at)
                and row["startAt"] + row.get("configSnapshot", event["config"])["durationMinutes"] * 60 > now]
        if not rows:
            raise ValueError("There is no upcoming session for this event.")
        row = rows[0]
        participants = set(row["participants"])
        access = set(event["members"]) | (participants - set(event.get("revokedAccess", ()))) | {event.get("ownerId")}
        if event["config"]["visibility"] != "public" and actor not in access:
            raise PermissionError("You don't have access to this event.")
        if action == "join" and actor in participants:
            return "You're already registered for this session."
        if action == "leave" and actor not in participants:
            return "You're not registered for this session."
        if action == "join":
            if requires_application(event["config"]) and actor not in event["members"]:
                raise PermissionError("Apply for this event before joining.")
            if len(participants) >= event["config"]["maxPlayers"]:
                raise ValueError("This session is full.")
            participants.add(actor)
        else:
            participants.remove(actor)
        await self.participate(event_id, row["startAt"], sorted(participants), revision=row["revision"], expected_event=event,
                               restore_actor=actor if action == "join" else None)
        return "You joined the next session." if action == "join" else "You left the next session."

    async def transition(self, event_id, start_at, status, *, revision, attendance=None, event_revision=None,
                         moderation_audit=None):
        event = await self.get(event_id)
        if event_revision is not None and event_revision != event["revision"]:
            raise ManagementConflictError("Event changed before the occurrence transition.")
        if status == "active" and event["status"] != "active":
            raise ValueError("Paused/deleted events cannot start occurrences.")
        key = f"occurrence.v2:{event_id}:{int(start_at)}"
        before = await self.storage.get(key)
        allowed = {"scheduled": {"active", "cancelled"}, "active": {"completed", "cancelled"},
                   "cancelled": set(), "completed": set()}
        if before is None or status not in allowed.get(before["status"], set()):
            raise ValueError("Invalid occurrence lifecycle transition.")
        if type(revision) is not int or revision != before["revision"]:
            raise ManagementConflictError("Occurrence changed; reload.")
        after = {**before, "status": status, "revision": revision + 1}
        lifecycle_evidence(event, before, after, now=self.clock())
        if attendance is not None:
            if status != "completed":
                raise ValueError("Record attendance only when completing an occurrence.")
            after["attendance"] = member_ids(attendance)
            if not set(after["attendance"]).issubset(before["participants"]):
                raise ValueError("Attendance must belong to this occurrence's participants.")
        checks = {self.key(event_id): event, "effect.v1:" + event_id: None, key: before}
        writes = {key: after}
        if moderation_audit is not None:
            # Internal continuation of the trusted moderator contract, never a
            # caller-supplied field on the existing transition API.
            if (status != "cancelled" or type(event_revision) is not int
                    or event["status"] != "active" or event["config"]["visibility"] != "public"
                    or event.get("official") is True
                    or before["startAt"] + before.get("configSnapshot", event["config"])["durationMinutes"] * 60 <= self.clock()):
                raise ValueError("Lobby is unavailable for moderation.")
            audit_key = f"moderation.v1:{before['id']}:{revision}"
            checks[audit_key] = None
            writes[audit_key] = {"eventId": event_id, "startAt": before["startAt"],
                                 "eventRevision": event_revision, "occurrenceRevision": revision,
                                 "actorId": moderation_audit["actorId"], "reason": moderation_audit["reason"],
                                 "action": "cancelled", "at": self.clock()}
        if not await self.storage.transact(checks=checks, writes=writes):
            raise ManagementConflictError("Occurrence changed; reload.")
        return after

    async def claim_reminder(self, event_id, start_at, member_id):
        """At-most-once dispatch reservation, NOT proof of delivery."""
        member_ids([member_id])
        event = await self.get(event_id)
        key = f"occurrence.v2:{event_id}:{int(start_at)}"
        row = await self.storage.get(key)
        if (event["status"] != "active" or event["config"].get("remindersEnabled") is False or
                not row or row["status"] != "scheduled" or member_id not in row["participants"]):
            return False
        return await self.storage.compare_and_set(f"reminder.v2:{event_id}:{int(start_at)}:{member_id}",
                                                  None, {"claimedAt": self.clock(), "state": "reserved"})
