"""The handler replayed on real recorded moments from the field test (Star Citizen 4.10.2, October 2026)."""
import itertools
import time

from services.sc_telemetry.handler import Handler
from services.sc_telemetry.normalize import normalize
from tests.star_citizen.telemetry import (
    ids,
    load_frames,
    replay,
)


def _clock(date: str, clock: str) -> float:
    return time.mktime(time.strptime(f"{date} {clock}", "%Y-%m-%d %H:%M:%S"))


# --- normalisation -------------------------------------------------------------------------------------------


def test_missing_fields_read_as_defaults():
    state = normalize({"actor": {"state": {"locomotion": "ACTOR_LOCOMOTION_STATE_ON_FOOT", "uec_balance": "42"}}})
    assert state["player"]["locomotion"] == "on_foot"
    assert state["player"]["uec_balance"] == 42
    assert state["player"]["health"] == 0.0
    assert state["vehicle"] is None


def test_ship_identity_comes_from_name_and_class():
    vehicle = {"state": {"name": "DRAK_Cutter_907038284543", "class_name": "DRAK_Cutter",
                         "type": "VEHICLE_TYPE_SPACESHIP"}}
    ship = normalize({"vehicle": vehicle})["vehicle"]
    assert ship["instance_id"] == "907038284543"
    assert ship["class_name"] == "DRAK_Cutter"
    assert ship["manufacturer"] == "Drake"
    assert ship["power"]["engines"] is False  # missing power flag = off


def test_heading_needs_a_planet_frame():
    space = normalize({"vehicle": {"state": {"flight": {"instruments": {"altitude": 3.4028235e38, "heading": 140}}}}})
    planet = normalize({"vehicle": {"state": {"flight": {"instruments": {"altitude": 1523.4, "heading": 304.28}}}}})
    assert space["derived"]["in_planet_frame"] is False and space["derived"]["heading_valid"] is False
    assert planet["derived"]["in_planet_frame"] is True and planet["derived"]["heading_valid"] is True


def test_an_unknown_value_from_a_newer_game_keeps_the_frame():
    # proto3 enums are open: a value the schema lacks arrives as its number.
    state = normalize({"actor": {"state": {"locomotion": 9, "uec_balance": "7"}},
                       "vehicle": {"state": {"name": "DRAK_Cutter_1", "annunciators": {"shld": 12}}}})
    assert state["player"]["locomotion"] == "unknown_9"
    assert state["player"]["uec_balance"] == 7
    assert state["vehicle"]["lights"]["shld"] == "unknown_12"
    assert state["broken"] == []


def test_a_part_that_cannot_be_read_leaves_the_rest():
    state = normalize({"actor": {"state": {"locomotion": "ACTOR_LOCOMOTION_STATE_ON_FOOT"}},
                       "weapons": {"countermeasures": [{"type": "COUNTERMEASURE_TYPE_DECOY", "amount": "lots"}]}})
    assert state["player"]["locomotion"] == "on_foot"
    assert state["weapons"] is None
    assert state["broken"] and state["broken"][0].startswith("weapons")


def test_radar_altitude_equal_to_altitude_is_no_reading():
    state = normalize({"vehicle": {"state": {"flight": {"instruments": {"altitude": 1606.0,
                                                                         "radar_altitude": 1606.0}}}}})
    assert state["derived"]["radar_valid"] is False


# --- recorded moments --------------------------------------------------------------------------------------------


def test_planet_yaw_heading_follows_the_nose():
    _, _, states = replay(load_frames("planet_yaw_2026-10-26.jsonl"))
    headings = [s["vehicle"]["instruments"]["heading"] for _, s in states if s["derived"]["heading_valid"]]
    assert abs(headings[0] - 304.28) < 0.5
    assert abs(headings[-1] - 40.52) < 0.5


def test_planet_arrival_makes_heading_valid():
    _, _, states = replay(load_frames("planet_arrival_2026-10-26.jsonl"))
    before = [s for t, s in states if t < _clock("2026-10-26", "22:33:30")]
    after = [s for t, s in states if t > _clock("2026-10-26", "22:33:45")]
    assert not any(s["derived"]["heading_valid"] for s in before)
    assert all(s["derived"]["in_planet_frame"] for s in after)


def test_quantum_jump_is_detected_and_heading_is_not_trusted():
    _, events, states = replay(load_frames("vulture_jump_2026-10-27.jsonl"))
    assert ids(events).count("jump_started") == 1
    jumping = [s for _, s in states if s["derived"]["in_jump"]]
    assert jumping and not any(s["derived"]["heading_valid"] for s in jumping)


def test_module_separation_and_docking_change_the_vehicle():
    _, events, _ = replay(load_frames("module_separation_2026-10-27.jsonl"))
    changes = [e.data["vehicle"] for e in events if e.type == "vehicle_changed"]
    assert changes == ["DRAK Command Module", "DRAK Ironclad"]


def test_eva_flicker_at_the_door_is_smoothed():
    _, _, states = replay(load_frames("eva_door_2026-10-27.jsonl"))
    seen = [s["player"]["locomotion"] for _, s in states]
    flips = sum(1 for a, b in itertools.pairwise(seen) if a != b)
    assert flips <= 3  # seated -> on foot -> eva, not dozens of flips
    assert seen[-1] == "eva"


def test_combat_reports_hits_shields_engines_lock_and_powerplant():
    _, events, _ = replay(load_frames("combat_2026-10-28.jsonl"))
    found = ids(events)
    for expected in ("proximity_warning", "locked_on", "under_fire", "shields_down", "engines_damaged",
                     "powerplant_offline"):
        assert expected in found, expected


def test_grenade_then_respawn():
    _, events, _ = replay(load_frames("grenade_respawn_2026-10-28.jsonl"))
    found = ids(events)
    assert found.count("health_low") == 1
    assert found.count("player_down") == 1
    assert found.count("respawned") == 1
    assert found.index("health_low") < found.index("player_down") < found.index("respawned")


def test_countermeasure_burst_size_is_learnt():
    recorded = load_frames("countermeasures_2026-10-28.jsonl")
    handler, _, _ = replay(recorded)
    last = {cm["type"]: cm.get("amount", 0) for cm in recorded[-1][1]["weapons"]["countermeasures"]}
    cms = handler.state["weapons"]["countermeasures"]
    assert cms["decoy"]["count"] == last["COUNTERMEASURE_TYPE_DECOY"] < 96 and cms["decoy"]["burst"] == 2
    assert cms["noise"]["count"] == last["COUNTERMEASURE_TYPE_NOISE"] == 4 and cms["noise"]["burst"] == 2


def test_ursa_sends_no_vehicle_frame():
    handler, events, _ = replay(load_frames("ursa_2026-10-28.jsonl"))
    assert handler.state["vehicle"] is None
    assert handler.state["player"]["locomotion"] == "seated"
    assert handler.state["weapons"]["weapons"]
    assert not [e for e in events if e.type == "vehicle_changed"]
    assert [e.data["vehicle"] for e in events if e.type == "ground_vehicle_entered"] == ["RSI Ursa Rover"]


def test_boarding_a_ship_is_not_mistaken_for_a_ground_vehicle():
    # The Ironclad's vehicle frame arrived 6-9 s after sitting down in each seat.
    _, events, _ = replay(load_frames("module_separation_2026-10-27.jsonl"))
    assert "ground_vehicle_entered" not in ids(events)


def test_sprint_exhaustion():
    _, events, _ = replay(load_frames("sprint_2026-10-27.jsonl"))
    assert ids(events).count("exhausted") == 1


def test_power_restart():
    _, events, _ = replay(load_frames("power_restart_2026-10-27.jsonl"))
    found = ids(events)
    assert "powerplant_offline" in found and "powerplant_online" in found
    assert found.index("powerplant_offline") < found.index("powerplant_online")


def _ship(gear: str, prox: str) -> dict:
    return {"vehicle": {"state": {
        "name": "DRAK_Cutter_907038284543", "class_name": "DRAK_Cutter",
        "annunciators": {"prox": f"ANNUNCIATOR_STATE_{prox.upper()}"},
        "power": {"powerplants": True, "engines": True},
        "flight": {"instruments": {"altitude": 900.0, "g_meter": {"current": 1.0}},
                   "state": {"gear": f"VEHICLE_COMPONENT_DEPLOYMENT_STATE_{gear.upper()}"}}}}}


def test_no_proximity_warning_with_the_gear_down():
    """Landing is meant to be close (user, 2026-10-30); with the gear up the warning still fires."""
    handler = Handler()
    fired = []
    frames = [(0.0, _ship("deployed", "nominal"))]
    frames += [(1.0 + i * 0.2, _ship("deployed", "major_on")) for i in range(10)]
    for gear in ("retracting", "deploying"):
        frames += [(frames[-1][0] + 0.2, _ship(gear, "major_on"))]
    for t, frame in frames:
        fired += ids(handler.update(frame, t))
    assert "proximity_warning" not in fired
    for i in range(10):
        fired += ids(handler.update(_ship("retracted", "major_on"), 10.0 + i * 0.2))
    assert "proximity_warning" in fired


# --- Star Citizen 5.0 ----------------------------------------------------------------------------------------


def test_a_game_before_5_0_sends_none_of_the_new_readouts():
    state = normalize({"actor": {"state": {"locomotion": "ACTOR_LOCOMOTION_STATE_SEATED"}},
                       "vehicle": {"state": {"name": "DRAK_Cutter_1"}}})
    ship = state["vehicle"]
    assert ship["hull"] is None and ship["shields"] is None and ship["quantum"] is None
    assert ship["master_mode"] is None and ship["doors"] is None
    assert state["player"]["location"] is None and state["game"] is None


def test_the_5_0_jump_is_read_from_the_quantum_drive_not_from_the_lights():
    """Recorded on PTU 5.0.205: THR is major only while the ship speeds up and brakes, nominal for the 80 seconds
    in between. The lights alone would end the jump after 17 seconds and start a second one."""
    _, events, states = replay(load_frames("quantum_jump_5_0_2026-12-18.jsonl"))
    jumps = [(event.type, event.time) for event in events if event.type.startswith("jump_")]
    assert [kind for kind, _ in jumps] == ["jump_started", "jump_finished"]
    assert 110 < jumps[1][1] - jumps[0][1] < 114  # the game's own estimate at the start was 111.6 s
    travelling = [state for _, state in states if state["derived"]["in_jump"]]
    assert travelling[0]["vehicle"]["quantum"]["eta_s"] > 100
    assert travelling[0]["vehicle"]["quantum"]["distance_m"] > 1e10
    assert travelling[len(travelling) // 2]["player"]["location"]["names"] == ["Nyx System"]


def test_the_5_0_state_names_hull_shields_mode_place_and_the_tracked_contract():
    handler, _, states = replay(load_frames("quantum_jump_5_0_2026-12-18.jsonl"))
    before = states[0][1]
    assert before["vehicle"]["hull"] == 1.0 and before["vehicle"]["shields"]["faces"] == [1.0]
    assert before["vehicle"]["master_mode"] == {"mode": "scm", "spooled": True}
    assert before["vehicle"]["manufacturer"] == "Aegis"
    assert before["player"]["location"]["names"][-1] == "People's Service Station Alpha"
    assert before["player"]["location"]["armistice"] is True
    assert before["player"]["contract"] is None  # not known until the game sends it
    after = handler.state
    assert after["game"] == {"state": "in_game", "mode": "SC_Default", "menu_open": False}
    assert after["player"]["location"]["jurisdiction"] == "Ungoverned"
    # The details came in two single frames; they are still there many frames later.
    assert after["player"]["contract"]["title"] == "NEW HIRE: Locate Missing Person"
    assert after["player"]["contract"]["objective"] == "Confirm Status of Missing Person"
    assert (after["player"]["contract"]["objectives_done"], after["player"]["contract"]["objectives_total"]) == (1, 2)
    assert after["broken"] == []


def test_a_contract_that_is_no_longer_tracked_is_forgotten():
    def frame(revision, details=None):
        tracked = {"revision": revision} | ({"details": details} if details else {})
        return {"actor": {"state": {"locomotion": "ACTOR_LOCOMOTION_STATE_ON_FOOT", "tracked_contract": tracked}}}

    handler = Handler()
    handler.update(frame(1), 0.0)
    handler.update(frame(2, {"title": "Haul cargo", "objectives_total": 3}), 1.0)
    handler.update(frame(2), 2.0)
    assert handler.state["player"]["contract"]["title"] == "Haul cargo"
    handler.update(frame(3), 3.0)
    assert handler.state["player"]["contract"] is None


def test_hull_damage_is_said_once_per_step_and_the_last_step_is_critical():
    def ship(hull):
        return {"vehicle": {"state": {"name": "DRAK_Cutter_1", "health": hull}}}

    handler = Handler()
    fired = []
    for t, hull in enumerate((1.0, 1.0, 0.9, 0.7, 0.68, 0.6, 0.2, 0.15, 0.0)):
        fired += handler.update(ship(hull), float(t))
    assert [(event.type, event.category, event.data["percent"]) for event in fired] == [
        ("hull_damaged", "must", 70), ("hull_critical", "critical", 20)]


def test_every_event_is_critical_or_must_and_danger_is_critical():
    from services.sc_telemetry.events import BY_ID, CRITICAL, MUST

    assert {spec.category for spec in BY_ID.values()} == {CRITICAL, MUST}
    assert BY_ID["player_down"].category == CRITICAL and BY_ID["under_fire"].category == CRITICAL
    assert BY_ID["gear_deployed"].category == MUST and BY_ID["uec_changed"].category == MUST
