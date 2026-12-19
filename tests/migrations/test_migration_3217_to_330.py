"""3.3.0: each Star Citizen Events switch becomes an information category."""

from unittest.mock import MagicMock

from services.migrations.migration_3217_to_330 import Migration3217To330

EVENTS = "skills.sc_game_events.main"


def _migrated(properties, module=EVENTS):
    wingman = {"name": "Laura", "skills": [{"module": module, "custom_properties": properties}]}
    out = Migration3217To330(MagicMock()).migrate_wingman(wingman)
    return {prop["id"]: prop["value"] for prop in out["skills"][0]["custom_properties"]}


def test_a_saved_switch_becomes_its_category():
    values = _migrated([
        {"id": "react_tm_shields", "value": True},
        {"id": "react_tm_under_fire", "value": True},
        {"id": "react_armistice_zone", "value": False},
    ])
    assert values == {
        "react_tm_shields": "important",
        "react_tm_under_fire": "critical",
        "react_armistice_zone": "unimportant",
    }


def test_group_switches_and_other_settings_keep_their_values():
    saved = [
        {"id": "react_mission", "value": False},
        {"id": "react_telemetry_combat", "value": True},
        {"id": "speak_about_events", "value": False},
        {"id": "source_money", "value": "telemetry"},
        {"id": "react_tm_gear", "value": "reference"},  # Already chosen: left alone.
    ]
    assert _migrated([dict(prop) for prop in saved]) == {prop["id"]: prop["value"] for prop in saved}


def test_another_skill_is_left_alone():
    assert _migrated([{"id": "react_tm_shields", "value": True}], module="skills.other.main") == {
        "react_tm_shields": True
    }
