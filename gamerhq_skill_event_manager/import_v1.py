"""Portable, deterministic six-table V1 -> Skill storage transformation.

The Host commits these intents and its authority barrier in one SQLite
transaction. This module never receives SQL, a database path or a Discord client.
"""
from __future__ import annotations

import copy
import hashlib
import json
from datetime import datetime
from zoneinfo import ZoneInfo

from .domain import EventConfig
from .migration import reconciliation_plan


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def build_import(snapshot, *, guild_id, decisions=None, now=0):
    if type(guild_id) is not int or guild_id <= 0:
        raise ValueError("A positive tenant identity is required.")
    decisions = decisions or {}
    plan = reconciliation_plan(snapshot)
    if any(int(row["guild_id"]) != guild_id for row in snapshot["events"] + snapshot["series"]):
        raise ValueError("A migration batch must contain exactly one tenant.")
    event_rows = {int(row["id"]): row for row in snapshot["events"]}
    for table in ("members", "messages", "voiceNotifications", "timeProposals"):
        for row in snapshot.get(table, []):
            if int(row["event_id"]) not in event_rows:
                raise ValueError("Orphan/cross-tenant event relation blocks migration.")
    for review in plan["manualReview"]:
        if review["reason"] == "orphan_series":
            raise ValueError("Recover orphan series before migration.")
        decision = decisions.get(review["eventId"], {})
        if review["reason"] == "multiple_channels" and decision.get("channelId") is None:
            raise ValueError("Select a verified persistent channel for each ambiguous series.")
        if review["reason"] == "visibility_conflict" and decision.get("visibility") != "private":
            raise ValueError("Privacy conflicts require explicit private reconciliation.")
        # Finite legacy policies are preserved automatically, never extended.
    writes = {}
    aliases = {}
    for definition in plan["definitions"]:
        rows = [event_rows[int(value)] for value in definition["legacyEventIds"]]
        legacy = definition["legacy"]
        recurring = definition["kind"] == "recurring"
        event_id = f"series-{legacy['id']}" if recurring else str(legacy["id"])
        zone = legacy.get("timezone_name", "Europe/Berlin")
        anchor = int(legacy["first_start_at"] if recurring else legacy["start_at"])
        local = datetime.fromtimestamp(anchor, ZoneInfo(zone))
        decision = decisions.get(definition["id"], {})
        visibility = decision.get("visibility", legacy.get("visibility", "public"))
        if visibility == "public" and any(row.get("visibility") == "private" for row in rows):
            raise ValueError("Migration cannot widen private visibility.")
        config = EventConfig.parse({"name": legacy["title"], "kind": "recurring" if recurring else "once",
            "startDate": local.date().isoformat(), "localTime": local.strftime("%H:%M"), "timezone": zone,
            "weekdays": definition.get("weekdays", []), "description": legacy.get("note", ""),
            "game": str(legacy.get("game_id") or ""), "visibility": visibility, "maxPlayers": int(legacy["max_players"]),
            "durationMinutes": int(legacy.get("duration_minutes") or 120), "chatEnabled": True, "voiceEnabled": True,
            "voiceLeadMinutes": int(legacy.get("invite_lead_minutes", 15))})
        upcoming = [row for row in rows if row.get("status") == "scheduled" and int(row["start_at"]) >= now]
        selected = min(upcoming, key=lambda row: row["start_at"]) if upcoming else (rows[-1] if rows else None)
        selected_members = [row for row in snapshot.get("members", []) if selected and row["event_id"] == selected["id"]]
        channel = decision.get("channelId", definition.get("selectedChannelId", legacy.get("private_channel_id")))
        candidates = definition.get("channelCandidates", [int(legacy["private_channel_id"])] if legacy.get("private_channel_id") else [])
        if channel is not None and int(channel) not in candidates:
            raise ValueError("Persistent channel selection must reference a preserved legacy mapping.")
        event = {"id": event_id, "ownerId": str(legacy["host_id"]), "revision": 1,
            "status": "active" if legacy.get("status") in ("active", "scheduled") else "paused",
            "config": config.to_dict(), "members": sorted({str(row["user_id"]) for row in selected_members if row["status"] == "joined"}),
            "invited": sorted({str(row["user_id"]) for row in selected_members if row["status"] == "invited"}),
            "resourceKey": f"event:{event_id}", "chat": {"channelId": str(channel)} if channel else None,
            "createdAt": int(legacy.get("created_at") or anchor), "legacy": copy.deepcopy(legacy),
            "legacyEventIds": [row["id"] for row in rows]}
        if recurring:
            event["legacyRecurrence"] = {"firstStartAt": anchor, "untilAt": legacy.get("until_at"),
                "occurrenceLimit": legacy.get("occurrence_limit"), "weekdays": list(config.weekdays)}
        writes["event.v2:" + event_id] = event
        for row in rows:
            occurrence_id = f"{event_id}:{row['start_at']}"
            members = [member for member in snapshot.get("members", []) if member["event_id"] == row["id"]]
            occurrence = {"id": occurrence_id, "eventId": event_id, "legacyEventId": row["id"],
                "startAt": row["start_at"], "status": row["status"] if row["status"] in ("scheduled", "active", "completed", "cancelled") else "completed",
                "participants": sorted({str(member["user_id"]) for member in members if member["status"] == "joined"}),
                "attendance": [], "voice": {"channelId": str(row["voice_channel_id"])} if row.get("voice_channel_id") else None,
                "revision": 1, "configSnapshot": config.to_dict(), "legacy": copy.deepcopy(row), "legacyMembers": copy.deepcopy(members)}
            key = "occurrence.v2:" + occurrence_id
            if key in writes:
                raise ValueError("Ambiguous duplicate series/start identities require reconciliation.")
            writes[key] = occurrence
            aliases[str(row["id"])] = {"eventId": event_id, "startAt": row["start_at"], "legacyEventId": row["id"]}
    for table in ("series", "events", "members", "messages", "voiceNotifications", "timeProposals"):
        for index, row in enumerate(snapshot.get(table, [])):
            writes[f"legacy.v1:{table}:{index}"] = copy.deepcopy(row)
    for ident, alias in aliases.items():
        writes["legacy-reference.v1:" + ident] = alias
    writes["migration.v1"] = {"schemaVersion": 1, "guildId": str(guild_id), "sourceHash": digest(snapshot),
        "counts": {table: len(snapshot.get(table, [])) for table in ("series", "events", "members", "messages", "voiceNotifications", "timeProposals")}}
    return {"schemaVersion": "event-manager-import.1", "guildId": str(guild_id), "skillId": "event-manager",
            "sourceHash": digest(snapshot), "writes": writes, "targetHash": digest(writes), "deleteChannels": []}
