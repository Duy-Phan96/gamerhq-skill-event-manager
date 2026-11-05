from pathlib import Path

from skill_runtime.devtools import audit_skill_source, validate_skill_factory, validate_skill_package_metadata

from gamerhq_skill_event_manager import create_skill


def test_public_factory_and_source_are_portable():
    root = Path(__file__).resolve().parents[1]
    assert validate_skill_factory(create_skill, expected_skill_id="event-manager").version == "0.1.2"
    assert audit_skill_source([root / "gamerhq_skill_event_manager"]).passed
    metadata = validate_skill_package_metadata(root / "pyproject.toml")
    assert metadata.skill_id == create_skill().manifest.id
