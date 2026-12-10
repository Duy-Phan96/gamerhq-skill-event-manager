"""Private, tenant-scoped Event application operations (native one-time events)."""
from __future__ import annotations

import hashlib
import json
import uuid

from skill_runtime import ManagementConflictError

from .application_policy import MAX_ANSWER_LENGTH, MAX_QUESTIONS, QUESTION_ID, answers_for, requires_application
from .domain import EventConfig, integer, member_ids
from .service import ID

MAX_ATTEMPTS = 5
NOTIFICATION_CLAIM_SECONDS = 120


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

    async def _event(self, event_id, *, message="This event is unavailable."):
        try:
            return await self.events.get(event_id)
        except ValueError:
            raise PermissionError(message) from None

    async def _occurrence(self, event):
        if event["config"]["kind"] != "once":
            return None, None
        stamp = EventConfig.parse(event["config"]).first_instant()
        key = f"occurrence.v2:{event['id']}:{stamp}"
        return key, await self.storage.get(key)

    def _closed(self, event, application, row=None):
        if application["status"] != "pending":
            return False
        if (self._ended(event) or event.get("applicationPolicyRevision") != application["policyRevision"]
                or (row is not None and row["status"] != "scheduled")):
            return True
        if event["config"]["visibility"] == "private":
            actor = application["memberId"]
            return (actor not in self.events.pending_invitee_ids(event) or
                    event.get("invitationExpiresAt", {}).get(actor) != application.get("inviteDeadline") or
                    event.get("applicationInviteGenerations", {}).get(actor) != application.get("inviteGeneration"))
        return False

    @staticmethod
    def _redacted(application):
        # Answers are needed only for a pending decision. Retain the status and
        # opaque request IDs, not raw answers or guessable answer fingerprints.
        return {**application, "questions": [], "answers": {},
                "requests": dict.fromkeys(application["requests"])}

    def _view(self, event, application, *, details=False, row=None):
        result = {key: application[key] for key in (
            "eventId", "memberId", "revision", "status", "submittedAt", "policyRevision")}
        closed = self._closed(event, application, row)
        if closed:
            result.update(status="withdrawn", closedReason="event_changed_or_ended")
        for key in ("decidedAt", "decidedBy", "closedReason"):
            if key in application:
                result[key] = application[key]
        if application["status"] in ("accepted", "declined"):
            notification = self._notification_state(application)
            result.update(notificationState=notification,
                          notificationPending=notification in ("pending", "claimed"))
        if details:
            pending = application["status"] == "pending" and not closed
            result.update(questions=application["questions"] if pending else [],
                          answers=application["answers"] if pending else {})
        return result

    def _require_application_access(self, event, actor):
        if event["config"]["visibility"] == "private" and actor not in self.events.pending_invitee_ids(event):
            raise PermissionError("This event is unavailable.")

    async def _verify_snapshot(self, event, occurrence_key, row, applications=None):
        """Read-only atomic check of authorization and private response data."""
        checks = {self.events.key(event["id"]): event}
        if occurrence_key is not None:
            checks[occurrence_key] = row
        checks.update(applications or {})
        if not await self.storage.transact(checks=checks, writes={}):
            raise ManagementConflictError("Event or application changed. Reopen applications.")

    async def _open(self, event, actor):
        self._require_application_access(event, actor)
        if (event["status"] != "active" or self._ended(event) or
                event["config"]["kind"] != "once" or not event.get("ownerId")):
            raise ValueError("This event is not accepting applications.")
        occurrence_key, row = await self._occurrence(event)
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
        event = await self._event(event_id)
        occurrence_key, row = await self._open(event, actor)
        self._capacity(event, row)
        await self._verify_snapshot(event, occurrence_key, row)
        self._require_application_access(event, actor)
        if self._ended(event):
            raise ValueError("This event is not accepting applications.")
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
        event = await self._event(event_id)
        previous = await self.storage.get(key)
        # A retry returns the saved result (or its current status); it cannot
        # recreate a terminal application or create a second membership.
        if previous and request_id in previous["requests"]:
            if (not isinstance(answers, dict) or len(answers) > MAX_QUESTIONS or
                    any(not isinstance(k, str) or not QUESTION_ID.fullmatch(k) or
                        not isinstance(v, str) or len(v) > MAX_ANSWER_LENGTH for k, v in answers.items())):
                raise ValueError("Invalid application answers.")
            normalized = {k: v.strip() for k, v in answers.items() if v.strip()}
            fingerprint = previous["requests"][request_id]
            occurrence_key, row = await self._occurrence(event)
            await self._verify_snapshot(event, occurrence_key, row, {key: previous})
            if fingerprint is not None and not self._closed(event, previous, row) and fingerprint != self._fingerprint(normalized):
                raise ManagementConflictError("This confirmation was already used.")
            superseded = fingerprint is None and previous["status"] == "pending" and not self._closed(event, previous, row)
            result = self._view(event, previous, details=not superseded, row=row)
            if superseded:
                result["requestSuperseded"] = True
            return result
        # Reject ineligible private callers before revealing a revision mismatch.
        self._require_application_access(event, actor)
        self._revision(event_revision, event["revision"])
        occurrence_key, row = await self._open(event, actor)
        self._capacity(event, row)
        normalized = answers_for(event["config"], answers)
        if previous:
            if previous["status"] == "pending" and not self._closed(event, previous, row):
                raise ManagementConflictError("You already have a pending application.")
            if previous["status"] == "declined":
                raise ValueError("Your application was declined.")
            if len(previous["requests"]) >= MAX_ATTEMPTS:
                raise ValueError("Application attempt limit reached.")
        requests = dict.fromkeys(previous["requests"]) if previous else {}
        requests[request_id] = self._fingerprint(normalized)
        application = {"eventId": event_id, "memberId": actor,
                       "revision": previous["revision"] + 1 if previous else 1,
                       "policyRevision": event["applicationPolicyRevision"], "status": "pending",
                       "submittedAt": self.events.clock(), "eventName": event["config"]["name"],
                       "questions": event["config"].get("applicationQuestions", []),
                       "answers": normalized, "requests": requests}
        if event["config"]["visibility"] == "private":
            application["inviteDeadline"] = event.get("invitationExpiresAt", {}).get(actor)
            application["inviteGeneration"] = event.get("applicationInviteGenerations", {}).get(actor)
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
                    _, row = await self._occurrence(event)
                    # A historical application is not permission to read the
                    # current event title, especially after a visibility change.
                    result.append({**self._view(event, application, row=row),
                                   "name": application.get("eventName", "Event application")})
        return result

    async def get(self, event_id, actor):
        key = self.key(event_id, actor)
        application = await self.storage.get(key)
        if not application:
            raise ValueError("No application found.")
        event = await self.events.get(event_id)
        occurrence_key, row = await self._occurrence(event)
        await self._verify_snapshot(event, occurrence_key, row, {key: application})
        return self._view(event, application, details=True, row=row)

    def _host(self, event, actor):
        if event.get("ownerId") != member_ids([actor])[0]:
            raise PermissionError("Only the current event host can manage applications.")

    async def list(self, event_id, actor, *, after="", limit=20):
        event = await self._event(event_id, message="Only the current event host can manage applications.")
        self._host(event, actor)
        occurrence_key, row = await self._occurrence(event)
        integer(limit, "Application page size", 1, 25)
        prefix = self.prefix(event_id)
        if after:
            after = self.key(event_id, after)
        keys = await self.storage.list_keys(prefix=prefix, after=after, limit=limit + 1)
        snapshots = {key: await self.storage.get(key) for key in keys[:limit]}
        await self._verify_snapshot(event, occurrence_key, row, snapshots)
        result = [self._view(event, app, details=True, row=row) for app in snapshots.values() if app]
        return {"applications": result, "nextCursor": keys[limit - 1][len(prefix):] if len(keys) > limit else None,
                "eventRevision": event["revision"], "capacity": event["config"]["maxPlayers"],
                "members": len(event["members"])}

    async def withdraw(self, event_id, actor, *, revision):
        key = self.key(event_id, actor)
        app = await self.storage.get(key)
        if not app:
            raise ValueError("No application found.")
        event = await self.events.get(event_id)
        if app["status"] == "withdrawn" and type(revision) is int and revision == app["revision"] - 1:
            return self._view(event, app)
        self._revision(revision, app["revision"])
        if app["status"] != "pending":
            raise ValueError("Only pending applications can be withdrawn.")
        after = self._redacted({**app, "revision": revision + 1, "status": "withdrawn",
                                "decidedAt": self.events.clock(), "closedReason": "member_withdrawn"})
        if not await self.storage.transact(checks={self.events.key(event_id): event, key: app}, writes={key: after}):
            raise ManagementConflictError("Application changed. Reopen My Applications.")
        return self._view(event, after)

    async def review(self, event_id, actor, *, member_id, event_revision, revision, accept):
        if type(accept) is not bool:
            raise ValueError("Choose Accept or Decline.")
        event = await self._event(event_id, message="Only the current event host can manage applications.")
        self._host(event, actor)
        key = self.key(event_id, member_id)
        app = await self.storage.get(key)
        if not app:
            raise ValueError("No application found.")
        status = "accepted" if accept else "declined"
        if (type(revision) is int and type(event_revision) is int and app["status"] == status
                and app.get("decisionEventRevision") == event_revision and
                app.get("decidedBy") == actor and revision == app["revision"] - 1):
            return {**self._view(event, app), "synchronizationPending":
                    accept and member_id in event["members"] and event["status"] != "deleted"}
        self._revision(event_revision, event["revision"])
        self._revision(revision, app["revision"])
        _, row = await self._occurrence(event)
        if app["status"] != "pending" or self._closed(event, app, row):
            raise ValueError("This application is no longer pending.")
        occurrence_key, row = await self._open(event, member_id)
        after = self._redacted({**app, "revision": revision + 1, "status": status, "decidedBy": actor,
                 "decidedAt": self.events.clock(), "decisionEventRevision": event_revision, "notificationState": "pending"})
        if accept:
            self._capacity(event, row)
            private = event["config"]["visibility"] == "private"
            await self.events.update({**event["config"], "eventId": event_id, "revision": event_revision,
                "members": event["members"] + [member_id],
                "invited": [user for user in self.events.pending_invitee_ids(event) if user != member_id]},
                application_acceptance=(key, app, after), expected_event=event,
                accepting_invitee=member_id if private else None)
        else:
            if self._closed(event, app, row):
                raise ValueError("This application is no longer pending.")
            if not await self.storage.transact(checks={self.events.key(event_id): event, key: app, occurrence_key: row},
                                               writes={key: after}):
                raise ManagementConflictError("Application changed. Reopen applications.")
        return {**self._view(event, after), "synchronizationPending": accept}

    def _notification_state(self, app):
        # The earlier draft's flag meant pending, not proof of delivery.
        state = app.get("notificationState", "pending" if app.get("notificationPending") else "unconfirmed")
        if state == "claimed" and app["notificationAttempt"]["expiresAt"] <= self.events.clock():
            return "unconfirmed"
        return state

    async def claim_notification(self, event_id, actor, *, member_id, revision):
        """One private best-effort attempt per decision, via the existing Host DM adapter."""
        event = await self._event(event_id, message="Only the current event host can manage applications.")
        self._host(event, actor)
        key = self.key(event_id, member_id)
        app = await self.storage.get(key)
        if not app:
            raise ValueError("No application found.")
        self._revision(revision, app["revision"])
        if app["status"] not in ("accepted", "declined"):
            raise ValueError("Only a saved application decision can be notified.")
        state = self._notification_state(app)
        if state != "pending":
            return {"notificationState": state, "sendAuthorized": False}
        attempt = {"id": uuid.uuid4().hex, "claimedBy": actor,
                   "expiresAt": self.events.clock() + NOTIFICATION_CLAIM_SECONDS}
        after = {**app, "notificationState": "claimed", "notificationAttempt": attempt}
        after.pop("notificationPending", None)
        if not await self.storage.transact(checks={self.events.key(event_id): event, key: app}, writes={key: after}):
            raise ManagementConflictError("Application changed. Reopen applications.")
        # No retry token for a previously claimed send, no answers or title.
        return {"notificationState": "claimed", "sendAuthorized": True,
                "eventId": event_id, "memberId": app["memberId"], "revision": revision,
                "attemptId": attempt["id"], "expiresAt": attempt["expiresAt"]}

    async def finish_notification(self, event_id, actor, *, member_id, revision, attempt_id, delivered):
        """Record Discord's successful send response, not a read receipt."""
        if type(delivered) is not bool:
            raise ValueError("Delivery result must be confirmed or unconfirmed.")
        event = await self._event(event_id, message="Only the current event host can manage applications.")
        self._host(event, actor)
        key = self.key(event_id, member_id)
        app = await self.storage.get(key)
        if not app:
            raise ValueError("No application found.")
        self._revision(revision, app["revision"])
        attempt = app.get("notificationAttempt", {})
        if (app["status"] not in ("accepted", "declined") or not isinstance(attempt_id, str)
                or attempt.get("id") != attempt_id or attempt.get("claimedBy") != actor):
            raise ManagementConflictError("Notification attempt changed. Reopen applications.")
        target = "delivered" if delivered else "unconfirmed"
        if app.get("notificationState") == target:
            return {"notificationState": target}
        if app.get("notificationState") != "claimed":
            raise ManagementConflictError("Notification result already recorded.")
        after = {**app, "notificationState": target, "notificationRecordedAt": self.events.clock()}
        if not await self.storage.transact(checks={self.events.key(event_id): event, key: app}, writes={key: after}):
            raise ManagementConflictError("Application changed. Reopen applications.")
        return {"notificationState": target}

    async def close_stale(self, event_id):
        """Close stale pending records without touching membership or Discord."""
        event = await self.events.get(event_id)
        if "applicationPolicyRevision" not in event:
            return
        occurrence_key, row = await self._occurrence(event)
        async for key in self.events.keys(self.prefix(event_id)):
            app = await self.storage.get(key)
            if app and self._closed(event, app, row):
                after = self._redacted({**app, "status": "withdrawn", "revision": app["revision"] + 1,
                                       "closedReason": "event_changed_or_ended", "decidedAt": self.events.clock()})
                checks = {self.events.key(event_id): event, key: app}
                if occurrence_key:
                    checks[occurrence_key] = row
                await self.storage.transact(checks=checks, writes={key: after})
