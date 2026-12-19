"""Use the default Star Citizen loopback port for existing telemetry settings, and turn each
switch of the Star Citizen Events skill into the information category it stood for."""

from services.migrations.base_migration import BaseMigration

_EVENTS_MODULE = "skills.sc_game_events.main"
# `react_<group>` stays a switch for its whole group. Every other `react_...` setting was a switch
# per event and is now one of critical / important / reference / unimportant.
_EVENT_GROUP_SWITCHES = frozenset({
    "react_mission", "react_safety", "react_health", "react_ship", "react_money", "react_location",
    "react_session", "react_telemetry_combat", "react_telemetry_ship_alerts", "react_telemetry_flight",
    "react_telemetry_survival", "react_telemetry_body", "react_telemetry_wallet",
})
_CRITICAL_EVENTS = frozenset({
    "react_injury", "react_incapacitated", "react_tm_down", "react_tm_health", "react_tm_under_fire",
})


def event_switches_to_categories(config: dict) -> int:
    """On becomes the event's default category, off becomes unimportant. Returns how many changed."""
    changed = 0
    for entry in config.get("skills") or []:
        if not isinstance(entry, dict) or entry.get("module") != _EVENTS_MODULE:
            continue
        for prop in entry.get("custom_properties") or []:
            if not isinstance(prop, dict) or not isinstance(prop.get("value"), bool):
                continue
            name = prop.get("id")
            if not isinstance(name, str) or not name.startswith("react_") or name in _EVENT_GROUP_SWITCHES:
                continue
            if not prop["value"]:
                prop["value"] = "unimportant"
            else:
                prop["value"] = "critical" if name in _CRITICAL_EVENTS else "important"
            changed += 1
    return changed


class Migration3217To330(BaseMigration):
    """Migration from 3.2.17 to 3.3.0."""

    old_version = "3_2_17"
    new_version = "3_3_0"

    def migrate_settings(self, old: dict) -> dict:
        old.setdefault("sc_telemetry", {"enabled": True}).setdefault("port", 2942)
        old["sc_telemetry"].setdefault("confirmation_seconds", 15)
        return old

    def migrate_wingman(self, old: dict) -> dict:
        for command in old.get("commands") or []:
            for action in command.get("actions") or []:
                if isinstance(action, dict):
                    action.setdefault("sc_action", None)
        changed = event_switches_to_categories(old)
        if changed:
            self.log(f"- Star Citizen Events: {changed} switches became information categories")
        return old
