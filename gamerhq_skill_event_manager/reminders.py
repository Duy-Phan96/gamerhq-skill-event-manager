"""Host-only dispatch reservations for the existing event reminder preference."""
from collections.abc import Mapping
from .direct_invites import canonical_member

REMINDER_OPERATIONS = ("reminders-due", "reminder-claim")


def send_before(event, row):
    start = row["startAt"]
    # A configured zero-minute lead means at start, not silently disabled.
    # Limit the late window to one minute and never exceed session end.
    if event["config"]["voiceLeadMinutes"] == 0:
        return min(start + 60, start + row.get("configSnapshot", event["config"])["durationMinutes"] * 60)
    return start


def due(event, row, now):
    config = event["config"]
    if (event["status"] != "active" or row is None
            or config.get("remindersEnabled", config.get("voiceEnabled", False)) is not True):
        return False
    lead = config["voiceLeadMinutes"]
    statuses = ("scheduled", "active") if lead == 0 else ("scheduled",)
    return (row["status"] in statuses
            and row["startAt"] - lead * 60 <= now < send_before(event, row))


def targets(event, row):
    members = {member for member in row["participants"] if canonical_member(member)}
    members.difference_update(event.get("revokedAccess", ()))
    # Pending invitees and applications never qualify for personal reminders.
    members.difference_update(set(event["invited"]) - set(event["members"]))
    return sorted(members, key=int)


def card(event):
    chat = event.get("chat") or {}
    if (event["config"].get("chatEnabled") is True
            and chat.get("resourceKey") == event["resourceKey"]
            and canonical_member(chat.get("channelId")) and canonical_member(chat.get("messageId"))):
        return {key: chat[key] for key in ("channelId", "messageId", "resourceKey")}
    return None


def reservation_key(event_id, start, target):
    return f"reminder.v2:{event_id}:{start}:{target}"


class ReminderService:
    def __init__(self, events):
        self.events = events
        self.storage = events.storage

    async def current(self, event):
        now = self.events.clock()
        row = self.events.current_session(event, await self.events.occurrences(event["id"]), now)
        return row if due(event, row, self.events.clock()) else None

    def project(self, event, row):
        return {"eventId": event["id"], "name": event["config"]["name"], "startAt": row["startAt"],
                "eventRevision": event["revision"], "occurrenceRevision": row["revision"],
                "voiceEnabled": event["config"]["voiceEnabled"], "card": card(event),
                "sendBefore": send_before(event, row)}

    async def handle(self, ctx, op, payload):
        # The trusted Host's existing system invocation only. The Web adapter
        # and member interaction paths must not expose this transport.
        guild = getattr(ctx, "guild_id", None)
        if type(guild) is not int or not 0 < guild < 2**64 or getattr(ctx, "actor_id", None) is not None:
            raise PermissionError("Trusted Host reminder transport required.")
        if op == "reminders-due":
            if payload != {}:
                raise ValueError("Unexpected reminder query.")
            result = []
            for item in await self.events.list():
                event = await self.events.get(item["id"])
                row = await self.current(event)
                if row is None:
                    continue
                choices = targets(event, row)
                if card(event):
                    choices.insert(0, "chat")
                pending = []
                for target in choices:
                    if await self.storage.get(reservation_key(event["id"], row["startAt"], target)) is None:
                        pending.append(target)
                if pending:
                    result.append({**self.project(event, row), "targets": pending})
            return {"reminders": sorted(result, key=lambda item: (item["startAt"], item["eventId"]))}
        if op != "reminder-claim":
            raise ValueError("Unknown reminder operation.")
        fields = {"eventId", "startAt", "eventRevision", "occurrenceRevision", "target"}
        if (not isinstance(payload, Mapping) or set(payload) != fields
                or any(type(payload[key]) is not int or payload[key] < 1
                       for key in ("startAt", "eventRevision", "occurrenceRevision"))
                or (payload["target"] != "chat" and not canonical_member(payload["target"]))):
            raise ValueError("Invalid reminder dispatch request.")
        event = await self.events.get(payload["eventId"])
        row = await self.current(event)
        target = payload["target"]
        if (row is None or row["startAt"] != payload["startAt"] or event["revision"] != payload["eventRevision"]
                or row["revision"] != payload["occurrenceRevision"]
                or (target == "chat" and card(event) is None)
                or (target != "chat" and target not in targets(event, row))):
            return {"sendAuthorized": False}
        key = reservation_key(event["id"], row["startAt"], target)
        now = self.events.clock()
        if not due(event, row, now):
            return {"sendAuthorized": False}
        if not await self.storage.transact(checks={self.events.key(event["id"]): event,
                "occurrence.v2:" + row["id"]: row, "effect.v1:" + event["id"]: None, key: None},
                writes={key: {"claimedAt": now, "state": "reserved"}}):
            return {"sendAuthorized": False}
        return {**self.project(event, row), "target": target, "sendAuthorized": True}
