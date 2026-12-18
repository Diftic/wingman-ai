"""Star Citizen 5.0: a command goes through the game's own action while telemetry answers and the player sits in a
ship, and through the keyboard in every other case."""

import asyncio

import pytest

import services.command_executor as executor_module
from api.interface import CommandActionConfig, CommandConfig, CommandKeyboardConfig
from services.command_executor import CommandExecutor
from services.sc_telemetry import actions
from tests.star_citizen.gamelog import until

SEATED = {
    "actor": {"state": {"locomotion": "ACTOR_LOCOMOTION_STATE_SEATED"}},
    "vehicle": {"state": {"name": "AEGS_Avenger_1", "class_name": "AEGS_Avenger"}},
}
ON_FOOT = {"actor": {"state": {"locomotion": "ACTOR_LOCOMOTION_STATE_ON_FOOT"}}}


class FakeKeyboard:
    def __init__(self):
        self.pressed = []

    def press(self, code):
        self.pressed.append(code)

    def release(self, code):
        pass


@pytest.fixture
def keys(monkeypatch):
    fake = FakeKeyboard()
    monkeypatch.setattr(executor_module, "keyboard", fake)
    monkeypatch.setattr(executor_module.time, "sleep", lambda _s: None)
    monkeypatch.setattr(actions, "_refused_at", 0.0)
    return fake


def _command(name: str, *steps) -> CommandConfig:
    """Steps: a key, or (key, hold seconds)."""
    configs = [CommandKeyboardConfig(hotkey=step) if isinstance(step, str)
               else CommandKeyboardConfig(hotkey=step[0], hold=step[1]) for step in steps]
    return CommandConfig(name=name, actions=[CommandActionConfig(keyboard=config) for config in configs])


def _run(telemetry, game, frame, *commands):
    executor = CommandExecutor(config=None, audio_library=None, wingman_name="Computer", on_reset_history=None)

    async def run():
        await telemetry.apply_settings(True, "")
        await until(lambda: game.calls)
        for _ in range(8):
            game.send(frame)
            await asyncio.sleep(0.05)
        await until(lambda: telemetry.state() is not None)
        for command in commands:
            await executor.execute_action(command)
        await telemetry.stop()

    asyncio.run(run())


def test_a_command_with_a_game_action_presses_no_key(telemetry, game, keys):
    _run(telemetry, game, SEATED, _command("Toggle Landing System", "n"), _command("Cycle Target", "t"))
    assert game.actions == ["v_toggle_landing_system"]
    assert keys.pressed == ["t"]  # no action for it: the key as before


def test_what_the_game_does_not_take_is_pressed_instead(telemetry, game, keys):
    game.action_status["v_toggle_landing_system"] = "FILTERED"
    _run(telemetry, game, SEATED, _command("Toggle Landing System", "n"))
    assert game.actions == ["v_toggle_landing_system"] and keys.pressed == ["n"]


def test_a_rate_limited_action_is_not_pressed_on_top(telemetry, game, keys):
    """The game took it a moment ago: a key press now would toggle it back."""
    game.action_status["v_lights"] = "RATE_LIMITED"
    _run(telemetry, game, SEATED, _command("Toggle Headlights", "l"))
    assert keys.pressed == []


def test_on_foot_the_key_is_pressed_without_asking_the_game(telemetry, game, keys):
    _run(telemetry, game, ON_FOOT, _command("Toggle Headlights", "l"))
    assert game.actions == [] and keys.pressed == ["l"]


def test_a_sequence_sets_the_state_step_by_step_and_keeps_its_held_keys(telemetry, game, keys):
    launch = _command("Launch Sequence", "alt+n", "u", "i", ("space", 0.75), "n", "k")
    _run(telemetry, game, SEATED, launch)
    assert game.actions == ["v_atc_request", "v_power_set_on", "v_power_set_thrusters_on",
                            "v_retract_landing_system", "v_vtol_toggle"]
    assert keys.pressed == ["space"]


def test_without_telemetry_every_command_is_a_key_press(keys):
    executor = CommandExecutor(config=None, audio_library=None, wingman_name="Computer", on_reset_history=None)
    asyncio.run(executor.execute_action(_command("Toggle Landing System", "n")))
    assert keys.pressed == ["n"]


def test_eject_and_self_destruct_are_never_sent(telemetry, game, keys, monkeypatch):
    mapped = set(actions.COMMAND_ACTIONS.values()).union(*(steps.values() for steps in actions.STEP_ACTIONS.values()))
    assert not mapped & actions.NEVER
    monkeypatch.setitem(actions.COMMAND_ACTIONS, "boom", "v_self_destruct")
    _run(telemetry, game, SEATED, _command("Boom", "backspace"))
    assert game.actions == [] and keys.pressed == ["backspace"]
