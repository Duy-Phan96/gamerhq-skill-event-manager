from pathlib import Path
import tomllib

from skill_runtime.devtools import audit_skill_source, validate_skill_factory, validate_skill_package_metadata

from gamerhq_skill_event_manager import create_skill


def test_public_factory_and_source_are_portable():
    root = Path(__file__).resolve().parents[1]
    pyproject = root / "pyproject.toml"
    package_version = tomllib.loads(pyproject.read_text(encoding="utf-8"))["project"]["version"]
    assert validate_skill_factory(create_skill, expected_skill_id="event-manager").version == package_version
    assert audit_skill_source([root / "gamerhq_skill_event_manager"]).passed
    metadata = validate_skill_package_metadata(pyproject)
    assert metadata.skill_id == create_skill().manifest.id
