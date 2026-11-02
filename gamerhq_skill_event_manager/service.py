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

    async def list(self, *, include_deleted=False):
        result = []
        async for key in self.keys("event.v2:"):
            event = await self.storage.get(key)
            if event and (include_deleted or event["status"] != "deleted"):
                result.append(self.present(event))
        return result

    def present(self, event):
        preview = EventConfig.parse(event["config"]).preview(self.clock())
        if event.get("legacyRecurrence") and preview["nextOccurrence"] is not None:
            after = max(self.clock(), preview["nextOccurrence"] - 1)
            times = self.schedule(event, after=after, through=after + 8 * 86400)
            preview["nextOccurrence"] = times[0] if times else None
        return {**copy.deepcopy(event), "active": event["status"] == "active", **preview}

    def draft(self, payload):
        config = {k: v for k, v in payload.items() if k not in ("eventId", "revision", "members", "invited", "requestId", "ownerId", "convertLegacySchedule")}
        # Select-option values are strings in Management UI Schema V1.
        if isinstance(config.get("weekdays"), (list, tuple)):
            config["weekdays"] = [int(d) if isinstance(d, str) and d in "0123456" and len(d) == 1 else d for d in config["weekdays"]]
        return EventConfig.parse(config)

    async def validate(self, payload):
        config = self.draft(payload)
        event_id = payload.get("eventId")
        existing = await self.get(event_id) if event_id else None
        if existing is None and config.kind == "once" and config.preview(self.clock())["nextOccurrence"] is None:
            raise ValueError("A new one-time event must start in the future.")
        def ids(value):
            return member_ids([part.strip() for part in value.split(",") if part.strip()] if isinstance(value, str) else value)
        members = ids(payload.get("members", existing["members"] if existing else []))
        invited = ids(payload.get("invited", existing["invited"] if existing else []))
        if existing and existing.get("legacyRecurrence") and any(config.to_dict()[key] != existing["config"][key]
                for key in ("kind", "startDate", "localTime", "timezone", "weekdays")):
            if payload.get("convertLegacySchedule") is not True:
                raise ValueError("Explicitly confirm replacement of the legacy recurrence/end policy before changing its schedule.")
        if len(members) > config.maxPlayers:
            raise ValueError("Maximum players cannot be smaller than current membership.")
        if existing and any(len(row["participants"]) > config.maxPlayers for row in await self.occurrences(existing["id"])
                            if row["status"] in ("scheduled", "active")):
            raise ValueError("Maximum players cannot be smaller than existing occurrence participation.")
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
        if payload.get("ownerId") is not None:
            event["ownerId"] = member_ids([payload["ownerId"]])[0]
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
        if payload.get("convertLegacySchedule") is True:
            after.pop("legacyRecurrence", None)
        change = {"revision": before["revision"], "config": before["config"], "members": before["members"],
                  "invited": before["invited"], "at": self.clock()}
        lock_key = "effect.v1:" + before["id"]
        if not await self.storage.transact(checks={self.key(before["id"]): before, lock_key: None},
                writes={self.key(before["id"]): after, f"change.v2:{before['id']}:{before['revision']}": change}):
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
        if not await self.storage.transact(checks={self.key(event_id): before, "effect.v1:" + event_id: None},
                                          writes={self.key(event_id): after}):
            raise ManagementConflictError("Concurrent event edit; reload.")
        return self.present(after)

    async def reconcile(self, event_id, resources):
        event = await self.get(event_id)
        lock_key = "effect.v1:" + event_id
        token = {"token": str(uuid.uuid4()), "startedAt": self.clock()}
        if not await self.storage.transact(checks={self.key(event_id): event, lock_key: None}, writes={lock_key: token}):
            raise ManagementConflictError("Event synchronization is in progress; retry.")
        try:
            config = EventConfig.parse(event["config"])
            occurrences = await self.occurrences(event_id)
            for row in occurrences:
                if row.get("voice") and (row["status"] in ("completed", "cancelled") or event["status"] == "deleted" or not config.voiceEnabled):
                    if await resources.retire_voice(key="voice:" + row["id"]):
                        await self.storage.transact(checks={lock_key: token, "occurrence.v2:" + row["id"]: row},
                            writes={"occurrence.v2:" + row["id"]: {**row, "voice": None}})
            if event["status"] == "deleted":
                return event
            occurrences = await self.occurrences(event_id)
            now = self.clock()
            active = [row for row in occurrences if row["status"] in ("active", "scheduled") and
                      row["startAt"] + config.durationMinutes * 60 >= now]
            current = min(active, key=lambda row: row["startAt"]) if active else None
            allowed = set(event["members"]) | set(event["invited"]) | ({event["ownerId"]} if event.get("ownerId") else set())
            if current:
                allowed.update(current["participants"])
            preview = config.preview(now)
            text = f"**{config.name}**\n{config.description}\n{preview['summary']}\nStatus: {event['status']}"
            if current:
                text += f"\nCurrent/next: <t:{current['startAt']}:F> · {len(current['participants'])}/{config.maxPlayers} participants"
            area = await resources.ensure_area(key=event["resourceKey"], name=config.name,
                visibility=config.visibility, member_ids=tuple(sorted(int(value) for value in allowed)),
                chat_enabled=config.chatEnabled, overview=text[:4000])
            if current and event["status"] == "active" and config.voiceEnabled and now >= current["startAt"] - config.voiceLeadMinutes * 60:
                voice = await resources.ensure_voice(key="voice:" + current["id"], name=config.name,
                    member_ids=tuple(sorted(int(value) for value in set(current["participants"]) | ({event["ownerId"]} if event.get("ownerId") else set()))))
                await self.storage.transact(checks={lock_key: token, "occurrence.v2:" + current["id"]: current},
                    writes={"occurrence.v2:" + current["id"]: {**current, "voice": dict(voice)}})
            after = {**event, "chat": dict(area)}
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
        times = self.schedule(event, after=now, through=now + horizon_days * 86400)
        created = []
        for stamp in times:
            row = {"id": f"{event_id}:{stamp}", "eventId": event_id, "startAt": stamp,
                   "status": "scheduled", "participants": list(event["members"]) if config.autoEnroll else [],
                   "attendance": [], "voice": None, "revision": 1, "configSnapshot": config.to_dict()}
            if await self.storage.transact(checks={self.key(event_id): event, "effect.v1:" + event_id: None,
                    "occurrence.v2:" + row["id"]: None}, writes={"occurrence.v2:" + row["id"]: row}):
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
                        await self.storage.transact(checks={self.key(event_id): event, "effect.v1:" + event_id: None,
                            key: existing}, writes={key: after})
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
        times = [stamp + seconds for stamp in config.occurrences(after=after - seconds, through=through - seconds)]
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

    async def participate(self, event_id, start_at, members, *, revision):
        event = await self.get(event_id)
        if event["status"] != "active":
            raise ValueError("Event is not active.")
        members = member_ids(members)
        if len(members) > event["config"]["maxPlayers"]:
            raise ValueError("Occurrence is full.")
        key = f"occurrence.v2:{event_id}:{int(start_at)}"
        before = await self.storage.get(key)
        if before is None or before["status"] not in ("scheduled", "active"):
            raise ValueError("Occurrence is unavailable.")
        excluded = {str(row["user_id"]) for row in before.get("legacyMembers", []) if row.get("status") == "excluded"}
        if (set(members) - set(event["invited"])) & excluded:
            raise ValueError("A removed legacy participant requires a new explicit invitation before joining.")
        if type(revision) is not int or revision != before["revision"]:
            raise ManagementConflictError("Occurrence membership changed.")
        after = {**before, "participants": members, "revision": revision + 1}
        if not await self.storage.transact(checks={self.key(event_id): event, "effect.v1:" + event_id: None, key: before}, writes={key: after}):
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
        if not await self.storage.transact(checks={self.key(event_id): event, "effect.v1:" + event_id: None, key: before}, writes={key: after}):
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
