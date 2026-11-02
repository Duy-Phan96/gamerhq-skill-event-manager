"""Application operations through namespace-scoped public atomic storage."""
from __future__ import annotations

import copy
import hashlib
import json
import re
import time
import uuid

from skill_runtime import ManagementConflictError
from .domain import EventConfig, member_ids

ID = re.compile(r"^[a-zA-Z0-9-]{1,64}$")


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

    async def list(self):
        result = []
        async for key in self.keys("event.v2:"):
            event = await self.storage.get(key)
            if event and event["status"] != "deleted":
                result.append(self.present(event))
        return result

    def present(self, event):
        return {**copy.deepcopy(event), **EventConfig.parse(event["config"]).preview(self.clock())}

    def draft(self, payload):
        config = {k: v for k, v in payload.items() if k not in ("eventId", "revision", "members", "invited", "requestId")}
        # Select-option values are strings in Management UI Schema V1.
        if isinstance(config.get("weekdays"), (list, tuple)):
            config["weekdays"] = [int(d) if isinstance(d, str) and d in "0123456" and len(d) == 1 else d for d in config["weekdays"]]
        return EventConfig.parse(config)

    async def validate(self, payload):
        config = self.draft(payload)
        event_id = payload.get("eventId")
        existing = await self.get(event_id) if event_id else None
        members = member_ids(payload.get("members", existing["members"] if existing else []))
        invited = member_ids(payload.get("invited", existing["invited"] if existing else []))
        if len(members) > config.maxPlayers:
            raise ValueError("Maximum players cannot be smaller than current membership.")
        return {"config": config.to_dict(), "members": members, "invited": invited, **config.preview(self.clock())}

    async def create(self, payload, *, event_id=None):
        validated = await self.validate(payload)
        supplied_id = event_id or payload.get("requestId")
        if supplied_id is not None:
            self.key(supplied_id)
        event_id = supplied_id or str(uuid.uuid4())
        fingerprint = hashlib.sha256(json.dumps({key: validated[key] for key in ("config", "members", "invited")},
            sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        event = {"id": event_id, "revision": 1, "status": "active", "config": validated["config"],
                 "members": validated["members"], "invited": validated["invited"],
                 "resourceKey": f"event:{event_id}", "chat": None, "createdAt": self.clock(), "createFingerprint": fingerprint}
        if not await self.storage.compare_and_set(self.key(event_id), None, event):
            existing = await self.get(event_id)
            if supplied_id is not None and existing.get("createFingerprint") == fingerprint:
                return self.present(existing)
            raise ManagementConflictError("Event already exists.")
        return self.present(event)

    async def update(self, payload):
        before = await self.get(payload["eventId"])
        if before["status"] == "deleted":
            raise ValueError("Deleted events cannot be edited.")
        if type(payload.get("revision")) is not int or payload["revision"] != before["revision"]:
            raise ManagementConflictError("Reload before editing this event.")
        validated = await self.validate(payload)
        after = {**before, "revision": before["revision"] + 1,
                 "config": validated["config"], "members": validated["members"], "invited": validated["invited"]}
        # The prior state is part of the same atomic document until an audit
        # exporter is available. Bounded history fails explicitly at host size
        # limits; it is never silently discarded.
        after["changes"] = [*before.get("changes", []),
                            {"revision": before["revision"], "config": before["config"], "at": self.clock()}]
        if not await self.storage.compare_and_set(self.key(before["id"]), before, after):
            raise ManagementConflictError("Concurrent event edit; reload.")
        return self.present(after)

    async def set_status(self, event_id, revision, status):
        if status not in ("active", "paused", "deleted"):
            raise ValueError("Invalid event state.")
        before = await self.get(event_id)
        if type(revision) is not int or revision != before["revision"]:
            raise ManagementConflictError("Reload before changing this event.")
        if before["status"] == "deleted":
            raise ValueError("Deleted events are retained for history.")
        after = {**before, "status": status, "revision": revision + 1}
        if not await self.storage.compare_and_set(self.key(event_id), before, after):
            raise ManagementConflictError("Concurrent event edit; reload.")
        return self.present(after)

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
        times = config.occurrences(after=now, through=now + horizon_days * 86400)
        created = []
        for stamp in times:
            row = {"id": f"{event_id}:{stamp}", "eventId": event_id, "startAt": stamp,
                   "status": "scheduled", "participants": list(event["members"]) if config.autoEnroll else [],
                   "attendance": [], "voice": None, "revision": 1, "configSnapshot": config.to_dict()}
            if await self.storage.compare_and_set("occurrence.v2:" + row["id"], None, row):
                created.append(row)
            else:
                key = "occurrence.v2:" + row["id"]
                existing = await self.storage.get(key)
                if existing and (existing["status"] == "scheduled" or
                        (existing["status"] == "cancelled" and existing.get("cancellationReason") == "schedule_changed")):
                    after = {**existing, "status": "scheduled", "configSnapshot": config.to_dict()}
                    after.pop("cancellationReason", None)
                    if after != existing:
                        after["revision"] += 1
                        await self.storage.compare_and_set(key, existing, after)
        # Historical/completed rows remain immutable. Removed future slots are
        # cancelled, never deleted, so attendance and participation remain intact.
        for row in await self.occurrences(event_id):
            if row["status"] == "scheduled" and now < row["startAt"] <= now + horizon_days * 86400 and row["startAt"] not in times:
                await self.storage.compare_and_set("occurrence.v2:" + row["id"], row,
                                                   {**row, "status": "cancelled", "cancellationReason": "schedule_changed",
                                                    "revision": row["revision"] + 1})
        return created

    async def participate(self, event_id, start_at, members, *, revision):
        event = await self.get(event_id)
        if event["status"] != "active":
            raise ValueError("Event is not active.")
        members = member_ids(members)
        if len(members) > event["config"]["maxPlayers"]:
            raise ValueError("Occurrence is full.")
        key = f"occurrence.v2:{event_id}:{int(start_at)}"
        before = await self.storage.get(key)
        if before is None or before["status"] != "scheduled":
            raise ValueError("Occurrence is unavailable.")
        if type(revision) is not int or revision != before["revision"]:
            raise ManagementConflictError("Occurrence membership changed.")
        after = {**before, "participants": members, "revision": revision + 1}
        if not await self.storage.compare_and_set(key, before, after):
            raise ManagementConflictError("Occurrence membership changed.")
        return after

    async def transition(self, event_id, start_at, status, *, revision, attendance=None):
        event = await self.get(event_id)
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
        if attendance is not None:
            if status != "completed":
                raise ValueError("Record attendance only when completing an occurrence.")
            after["attendance"] = member_ids(attendance)
            if not set(after["attendance"]).issubset(before["participants"]):
                raise ValueError("Attendance must belong to this occurrence's participants.")
        if not await self.storage.compare_and_set(key, before, after):
            raise ManagementConflictError("Occurrence changed; reload.")
        return after

    async def claim_reminder(self, event_id, start_at, member_id):
        """At-most-once dispatch reservation, NOT proof of delivery."""
        member_ids([member_id])
        event = await self.get(event_id)
        key = f"occurrence.v2:{event_id}:{int(start_at)}"
        row = await self.storage.get(key)
        if event["status"] != "active" or not row or row["status"] != "scheduled" or member_id not in row["participants"]:
            return False
        return await self.storage.compare_and_set(f"reminder.v2:{event_id}:{int(start_at)}:{member_id}",
                                                  None, {"claimedAt": self.clock(), "state": "reserved"})
