"""Private, tenant-scoped Event application operations (native one-time events)."""
from __future__ import annotations

import hashlib
import json

from skill_runtime import ManagementConflictError

from .application_policy import answers_for, requires_application
from .domain import EventConfig, integer, member_ids
from .service import ID

MAX_ATTEMPTS = 5


class ApplicationService:
    def __init__(self, events):
        self.events = events
        self.storage = events.storage

    def prefix(self, event_id):
        self.events.key(event_id)
        return "application.v1:" + event_id + ":"

    def key(self, event_id, actor):
        return self.prefix(event_id) + member_ids([actor])[0]

    def _revision(self, value, expected):
        if type(value) is not int or value != expected:
            raise ManagementConflictError("The application or event changed. Reopen applications.")

    def _ended(self, event):
        return (event["status"] == "deleted" or not requires_application(event["config"])
                or EventConfig.parse(event["config"]).first_instant() <= self.events.clock())

    def _closed(self, event, application):
        return (application["status"] == "pending" and
                (self._ended(event) or event.get("applicationPolicyRevision") != application["policyRevision"]))

    def _view(self, event, application, *, details=False):
        result = {key: application[key] for key in (
            "eventId", "memberId", "revision", "status", "submittedAt", "policyRevision")}
        if self._closed(event, application):
            result.update(status="withdrawn", closedReason="event_changed_or_ended")
        for key in ("decidedAt", "decidedBy", "closedReason", "notificationPending"):
            if key in application:
                result[key] = application[key]
        if details:
            result.update(questions=application["questions"], answers=application["answers"])
        return result

    async def _open(self, event, actor):
        if (event["status"] != "active" or self._ended(event) or
                event["config"]["kind"] != "once" or not event.get("ownerId")):
            raise ValueError("This event is not accepting applications.")
        if event["config"]["visibility"] == "private" and actor not in self.events.pending_invitee_ids(event):
            raise PermissionError("This event is unavailable.")
        stamp = EventConfig.parse(event["config"]).first_instant()
        occurrence_key = f"occurrence.v2:{event['id']}:{stamp}"
        row = await self.storage.get(occurrence_key)
        if row is not None and row["status"] != "scheduled":
            raise ValueError("This event is not accepting applications.")
        if actor in event["members"] or actor == event["ownerId"] or (row and actor in row["participants"]):
            raise ValueError("You are already registered for this event.")
        return occurrence_key, row

    def _capacity(self, event, row):
        maximum = event["config"]["maxPlayers"]
        if len(event["members"]) >= maximum or (row and len(row["participants"]) >= maximum):
            raise ValueError("This event is full.")

    async def preview(self, event_id, actor, *, answers=None):
        actor = member_ids([actor])[0]
        event = await self.events.get(event_id)
        _, row = await self._open(event, actor)
        self._capacity(event, row)
        result = {"eventId": event_id, "eventRevision": event["revision"], "name": event["config"]["name"],
                  "questions": event["config"].get("applicationQuestions", [])}
        if answers is not None:
            result["answers"] = answers_for(event["config"], answers)
        return result

    async def submit(self, event_id, actor, *, event_revision, request_id, answers):
        actor = member_ids([actor])[0]
        if not isinstance(request_id, str) or not ID.fullmatch(request_id):
            raise ValueError("Review and confirm your application again.")
        key = self.key(event_id, actor)
        event = await self.events.get(event_id)
        previous = await self.storage.get(key)
        # A retry returns the saved result (or its current status); it cannot
        # recreate a terminal application or create a second membership.
        if previous and request_id in previous["requests"]:
            if not isinstance(answers, dict) or any(not isinstance(v, str) or len(v) > 500 for v in answers.values()):
                raise ValueError("Invalid application answers.")
            normalized = {k: v.strip() for k, v in answers.items() if isinstance(k, str) and v.strip()}
            fingerprint = self._fingerprint(normalized)
            if previous["requests"][request_id] != fingerprint:
                raise ManagementConflictError("This confirmation was already used.")
            return self._view(event, previous, details=True)
        self._revision(event_revision, event["revision"])
        occurrence_key, row = await self._open(event, actor)
        self._capacity(event, row)
        normalized = answers_for(event["config"], answers)
        if previous:
            if previous["status"] == "pending" and not self._closed(event, previous):
                raise ManagementConflictError("You already have a pending application.")
            if previous["status"] == "declined":
                raise ValueError("Your application was declined.")
            if len(previous["requests"]) >= MAX_ATTEMPTS:
                raise ValueError("Application attempt limit reached.")
        requests = dict(previous["requests"]) if previous else {}
        requests[request_id] = self._fingerprint(normalized)
        application = {"eventId": event_id, "memberId": actor,
                       "revision": previous["revision"] + 1 if previous else 1,
                       "policyRevision": event["applicationPolicyRevision"], "status": "pending",
                       "submittedAt": self.events.clock(), "questions": event["config"].get("applicationQuestions", []),
                       "answers": normalized, "requests": requests}
        if self._ended(event) or (event["config"]["visibility"] == "private" and
                actor not in self.events.pending_invitee_ids(event)):
            raise ValueError("This event is not accepting applications.")
        if not await self.storage.transact(checks={self.events.key(event_id): event, key: previous, occurrence_key: row},
                                           writes={key: application}):
            raise ManagementConflictError("Event or application changed. Reopen the event.")
        return self._view(event, application, details=True)

    @staticmethod
    def _fingerprint(answers):
        return hashlib.sha256(json.dumps(answers, sort_keys=True, separators=(",", ":")).encode()).hexdigest()

    async def mine(self, actor):
        actor = member_ids([actor])[0]
        result = []
        async for event_key in self.events.keys("event.v2:"):
            event = await self.storage.get(event_key)
            if event:
                application = await self.storage.get(self.key(event["id"], actor))
                if application:
                    result.append({**self._view(event, application), "name": event["config"]["name"]})
        return result

    async def get(self, event_id, actor):
        event = await self.events.get(event_id)
        application = await self.storage.get(self.key(event_id, actor))
        if not application:
            raise ValueError("No application found.")
        return self._view(event, application, details=True)

    def _host(self, event, actor):
        if event.get("ownerId") != member_ids([actor])[0]:
            raise PermissionError("Only the current event host can manage applications.")

    async def list(self, event_id, actor, *, after="", limit=20):
        event = await self.events.get(event_id)
        self._host(event, actor)
        integer(limit, "Application page size", 1, 25)
        prefix = self.prefix(event_id)
        if after:
            after = self.key(event_id, after)
        keys = await self.storage.list_keys(prefix=prefix, after=after, limit=limit + 1)
        result = []
        for key in keys[:limit]:
            app = await self.storage.get(key)
            if app:
                result.append(self._view(event, app, details=True))
        if await self.events.get(event_id) != event:
            raise ManagementConflictError("Event changed. Reopen applications.")
        return {"applications": result, "nextCursor": keys[limit - 1][len(prefix):] if len(keys) > limit else None,
                "eventRevision": event["revision"], "capacity": event["config"]["maxPlayers"],
                "members": len(event["members"])}

    async def withdraw(self, event_id, actor, *, revision):
        event = await self.events.get(event_id)
        key = self.key(event_id, actor)
        app = await self.storage.get(key)
        if not app:
            raise ValueError("No application found.")
        if app["status"] == "withdrawn" and revision == app["revision"] - 1:
            return self._view(event, app)
        self._revision(revision, app["revision"])
        if app["status"] != "pending":
            raise ValueError("Only pending applications can be withdrawn.")
        after = {**app, "revision": revision + 1, "status": "withdrawn", "decidedAt": self.events.clock(),
                 "closedReason": "member_withdrawn"}
        if not await self.storage.transact(checks={self.events.key(event_id): event, key: app}, writes={key: after}):
            raise ManagementConflictError("Application changed. Reopen My Applications.")
        return self._view(event, after)

    async def review(self, event_id, actor, *, member_id, event_revision, revision, accept):
        if type(accept) is not bool:
            raise ValueError("Choose Accept or Decline.")
        event = await self.events.get(event_id)
        self._host(event, actor)
        key = self.key(event_id, member_id)
        app = await self.storage.get(key)
        if not app:
            raise ValueError("No application found.")
        status = "accepted" if accept else "declined"
        if (app["status"] == status and app.get("decisionEventRevision") == event_revision and
                app.get("decidedBy") == actor and revision == app["revision"] - 1):
            return {**self._view(event, app), "synchronizationPending": accept}
        self._revision(event_revision, event["revision"])
        self._revision(revision, app["revision"])
        if app["status"] != "pending" or self._closed(event, app):
            raise ValueError("This application is no longer pending.")
        occurrence_key, row = await self._open(event, member_id)
        after = {**app, "revision": revision + 1, "status": status, "decidedBy": actor,
                 "decidedAt": self.events.clock(), "decisionEventRevision": event_revision, "notificationPending": True}
        if accept:
            self._capacity(event, row)
            private = event["config"]["visibility"] == "private"
            await self.events.update({**event["config"], "eventId": event_id, "revision": event_revision,
                "members": event["members"] + [member_id],
                "invited": [user for user in self.events.pending_invitee_ids(event) if user != member_id]},
                application_acceptance=(key, app, after), expected_event=event,
                accepting_invitee=member_id if private else None)
        elif not await self.storage.transact(checks={self.events.key(event_id): event, key: app, occurrence_key: row},
                                              writes={key: after}):
            raise ManagementConflictError("Application changed. Reopen applications.")
        return {**self._view(event, after), "synchronizationPending": accept}

    async def close_stale(self, event_id):
        """Close stale pending records without touching membership or Discord."""
        event = await self.events.get(event_id)
        if "applicationPolicyRevision" not in event:
            return
        async for key in self.events.keys(self.prefix(event_id)):
            app = await self.storage.get(key)
            if app and self._closed(event, app):
                after = {**app, "status": "withdrawn", "revision": app["revision"] + 1,
                         "closedReason": "event_changed_or_ended", "decidedAt": self.events.clock()}
                await self.storage.transact(checks={self.events.key(event_id): event, key: app}, writes={key: after})
