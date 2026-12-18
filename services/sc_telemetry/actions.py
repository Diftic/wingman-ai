"""Star Citizen commands through the game's own actions instead of key presses (Star Citizen 5.0).

The telemetry service of 5.0 also takes actions: `TriggerGameAction` with the name of one of the game's functions
("v_toggle_landing_system"). A command that has such an action is sent that way while the game answers on
telemetry and the player sits in a vehicle: it needs no key binding, and the game does not have to be the window in
front. Everything else, and every action the game does not take, is pressed on the keyboard as before.

Which command has which action is decided by the command's name, as the Star Citizen template names it. A user
who renames a command gets the key press back. The two sequences are mapped step by step, by the key of the step.

The game says OK when it took the action, not when the ship did it: the state on the stream tells.
Seen live on PTU 5.0.205 (2026-12-18): ship actions answer MAP_INACTIVE outside a seat, a second call inside the
game's debounce time answers RATE_LIMITED, some answer FILTERED (thrusters on, weapons off, the speed limiter).
"""
from __future__ import annotations

import asyncio
import time

import grpc

from api.enums import LogType
from services.printr import Printr
from services.sc_telemetry import reader
from services.sc_telemetry.passphrase import read_passphrase
from services.sc_telemetry.schema import TRIGGER_METHOD, action_classes
from services.star_citizen.game_folder import ENVIRONMENTS

CALL_TIMEOUT_S = 1.5
REFUSED_RETRY_S = 60.0
"""After the game refused the passphrase no action is tried for this long: five quick failures lock telemetry."""

NEVER = frozenset({"v_eject", "v_emergency_exit", "v_self_destruct"})
"""Never sent, whatever a table or a caller says."""

COMMAND_ACTIONS: dict[str, str] = {
    "flight ready": "v_flightready",
    "next operator mode": "v_operator_mode_cycle_forward",
    "toggle light amplification": "v_light_amplification_toggle",
    "toggle decoupled mode": "v_ifcs_vector_decoupling_toggle",
    "toggle landing system": "v_toggle_landing_system",
    "toggle vtol": "v_vtol_toggle",
    "cycle configuration": "v_transform_cycle",
    "contact atc": "v_atc_request",
    "request landing permission": "v_atc_request",
    "request departure": "v_atc_request",
    "toggle quantum or navigation or scm or master mode": "v_master_mode_cycle",
    "initiate quantum jump": "v_toggle_qdrive_engagement",  # the template holds the left mouse button for it
    "ping area for resources and vehicles": "v_invoke_ping",
    "switch mining laser": "v_toggle_mining_laser_type",
    "toggle weapon gimbals": "v_weapon_gimbals_state_toggle",
    "toggle main power on or off": "v_power_toggle",
    "toggle thrusters": "v_power_toggle_thrusters",
    "toggle shields": "v_power_toggle_shields",
    "toggle weapons": "v_power_toggle_weapons",
    "toggle headlights": "v_lights",
}
"""The whole command is one action of the game. Keys: the template's command names, in lower case."""

STEP_ACTIONS: dict[str, dict[str, str]] = {
    # A sequence says what it wants, so its steps set the state where the key only toggles it.
    "launch sequence": {
        "alt+n": "v_atc_request", "u": "v_power_set_on", "i": "v_power_set_thrusters_on",
        "n": "v_retract_landing_system", "k": "v_vtol_toggle",
    },
    "landing sequence": {
        "k": "v_vtol_toggle", "n": "v_deploy_landing_system", "i": "v_power_set_thrusters_off",
        "u": "v_power_set_off",
    },
}
"""Sequences: the steps that are a plain key press, by their key. A held key (autoland) stays a key."""

DONE = frozenset({"ok", "rate_limited"})
"""Rate limited: the game took this action a moment ago. A key press on top would undo a toggle."""

_refused_at = 0.0
_logged: set[tuple[str, str]] = set()
printr = Printr()


def action_for_command(name: str) -> str | None:
    return COMMAND_ACTIONS.get(name.strip().lower())


def action_for_step(command_name: str, hotkey: str | None, hold: float | None) -> str | None:
    if not hotkey or hold:
        return None
    return STEP_ACTIONS.get(command_name.strip().lower(), {}).get(hotkey.strip().lower())


def send(address: str, secret: str | None, action: str) -> str:
    """One call to the game; blocking. The status in lower case ("ok", "map_inactive", ...), or the gRPC code
    ("unauthenticated", "unavailable", "deadline_exceeded") when the call itself failed."""
    request_cls, response_cls = action_classes()
    metadata = (("authorization", f"Bearer {secret}"),) if secret else None
    channel = grpc.insecure_channel(address)
    try:
        call = channel.unary_unary(TRIGGER_METHOD, request_serializer=lambda message: message.SerializeToString(),
                                   response_deserializer=response_cls.FromString)
        response = call(request_cls(action_name=action), timeout=CALL_TIMEOUT_S, metadata=metadata)
    except grpc.RpcError as error:
        return error.code().name.lower()
    finally:
        channel.close()
    status = response_cls.DESCRIPTOR.fields_by_name["status"].enum_type.values_by_number.get(response.status)
    return status.name.removeprefix("TRIGGER_GAME_ACTION_STATUS_").lower() if status else str(response.status)


async def trigger(action: str) -> bool:
    """True when the game took the action, so no key has to be pressed. False in every other case: telemetry is
    off or not answering, the player is not in a seat, the game refused, or the call failed."""
    global _refused_at
    from services.sc_telemetry.service import ScTelemetryService  # at call time: Core starts without telemetry

    if action in NEVER:
        return False
    service = ScTelemetryService()
    if not service.running or not service.answering:
        return False
    state = service.state()
    if state is None or state.get("vehicle") is None:
        return False  # the game takes ship actions from a seat only
    if _refused_at and time.monotonic() - _refused_at < REFUSED_RETRY_S:
        return False
    secret = await asyncio.to_thread(read_passphrase, service.game_path, ENVIRONMENTS)
    status = await asyncio.to_thread(send, reader.ADDRESS, secret, action)
    if status in ("unauthenticated", "resource_exhausted"):
        _refused_at = time.monotonic()
    done = status in DONE
    if done or (action, status) not in _logged:  # a refusal that repeats is logged once
        _logged.add((action, status))
        way = "" if done else "; the key is pressed instead"
        printr.print(f"[SC Telemetry] action {action}: {status}{way}", color=LogType.INFO, server_only=True)
    return done
