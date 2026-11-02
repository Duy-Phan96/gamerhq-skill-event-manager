"""Read-only V1 reconciliation; no Host imports, database writes or deletion."""
from __future__ import annotations

import copy
import hashlib
import json
from datetime import datetime
from zoneinfo import ZoneInfo


def reconciliation_plan(snapshot):
    """Keep the complete V1 snapshot and require review of ambiguous resources.

    This is a dry-run contract, not authorization to switch persistent authority.
    Legacy row IDs are references and are never reassigned to another entity.
    """
    if snapshot.get("schemaVersion") != "event-manager-v1-export.1":
        raise ValueError("Unsupported migration snapshot contract.")
    source = copy.deepcopy(snapshot)
    events = source.get("events", [])
    series = source.get("series", [])
    if not isinstance(events, list) or not isinstance(series, list):
        raise ValueError("Invalid migration snapshot.")
    seen = set()
    definitions = []
    grouped = {}
    for event in events:
        identity = (int(event["guild_id"]), int(event["id"]))
        if identity in seen:
            raise ValueError("Duplicate legacy event identity.")
        seen.add(identity)
        parent = event.get("series_id")
        if parent is None:
            definitions.append({"id": f"legacy-event-{event['id']}", "guildId": str(identity[0]),
                "legacyEventIds": [event["id"]], "kind": "once", "legacy": copy.deepcopy(event)})
        else:
            grouped.setdefault((identity[0], int(parent)), []).append(event)
    known = set()
    reviews = []
    for row in series:
        identity = (int(row["guild_id"]), int(row["id"]))
        if identity in known:
            raise ValueError("Duplicate legacy series identity.")
        known.add(identity)
        children = sorted(grouped.get(identity, []), key=lambda item: (item["start_at"], item["id"]))
        first = datetime.fromtimestamp(int(row["first_start_at"]), ZoneInfo(row["timezone_name"]))
        frequency = row["frequency"]
        if frequency == "daily":
            weekdays = list(range(7))
        elif frequency == "weekly":
            weekdays = [first.weekday()]
        elif frequency == "weekdays":
            days = row.get("weekdays", [])
            weekdays = json.loads(days) if isinstance(days, str) else list(days)
            if not weekdays or any(type(d) is not int or not 0 <= d <= 6 for d in weekdays):
                raise ValueError("Invalid legacy weekdays.")
        else:
            raise ValueError("Unsupported legacy frequency.")
        channels = sorted({int(event["private_channel_id"]) for event in children if event.get("private_channel_id")})
        visibility = {str(event.get("visibility", "public")) for event in children}
        definition = {"id": f"legacy-series-{row['id']}", "guildId": str(identity[0]), "kind": "recurring",
            "weekdays": sorted(set(weekdays)), "legacySeriesId": row["id"],
            "legacyEventIds": [event["id"] for event in children], "channelCandidates": channels,
            "selectedChannelId": str(channels[0]) if len(channels) == 1 else None,
            "legacy": copy.deepcopy(row)}
        definitions.append(definition)
        if len(channels) > 1:
            reviews.append({"eventId": definition["id"], "reason": "multiple_channels", "action": "Verify ownership and select persistent channel; retain all others."})
        if len(visibility) > 1 or (visibility and row.get("visibility", "public") not in visibility):
            reviews.append({"eventId": definition["id"], "reason": "visibility_conflict", "action": "Reconcile privately; never widen visibility automatically."})
        if row.get("until_at") or row.get("occurrence_limit"):
            reviews.append({"eventId": definition["id"], "reason": "legacy_end_policy", "action": "Preserve existing end condition until explicitly converted to indefinite recurrence."})
    for identity in set(grouped) - known:
        reviews.append({"guildId": str(identity[0]), "legacySeriesId": identity[1], "reason": "orphan_series", "action": "Recover missing parent before migration."})
    encoded = json.dumps(source, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    return {"schemaVersion": "event-manager-v2-reconciliation.1", "sourceSha256": hashlib.sha256(encoded).hexdigest(),
        "dryRun": True, "cutoverAllowed": False, "definitions": definitions, "manualReview": reviews,
        "sourceSnapshot": source, "deleteChannels": [],
        "blockers": ["Freeze V1 writes, verify backup, import all state transactionally and compare before switching authority.",
                     "Verify managed channel/message ownership and permissions before binding persistent event resources."]}
