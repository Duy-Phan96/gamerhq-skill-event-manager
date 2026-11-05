import asyncio
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from gamerhq_skill_event_manager import create_skill
from test_domain import config, timestamp
from test_service import Storage


def test_shared_management_contract_scopes_actor_and_occurrence_participation():
    async def scenario():
        skill = create_skill()
        ctx = SimpleNamespace(storage=Storage(), guild_id=1, actor_id=10, resources=None)
        created = await skill.handle(ctx, "create", {**config().to_dict(), "requestId": "stable", "ownerId": "20"})
        assert created["event"]["ownerId"] == "10"
        listed = await skill.handle(ctx, "list", {})
        assert len(listed["occurrences"]) > 1
        first, second = listed["occurrences"][:2]
        payload = {"occurrenceId": first["id"], "revision": first["revision"], "participants": "10,20"}
        await skill.handle(ctx, "occurrences-validate", payload)
        await skill.handle(ctx, "occurrences-update", payload)
        result = await skill.handle(ctx, "occurrences-get", {"occurrenceId": first["id"]})
        assert result["occurrence"]["participants"] == "10,20"
        other = await skill.handle(ctx, "occurrences-get", {"occurrenceId": second["id"]})
        assert other["occurrence"]["participants"] == "10"
        assert skill.manifest.management_ui.sections[0].fields[1].collection.operations.create_contract is None
        with pytest.raises(ValueError):
            await skill.handle(ctx, "occurrences-get", {"occurrenceId": "other:123"})
    with patch("gamerhq_skill_event_manager.service.time.time", return_value=timestamp("2030-01-06T00:00")):
        asyncio.run(scenario())
