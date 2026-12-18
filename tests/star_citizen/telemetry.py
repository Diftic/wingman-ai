"""Helpers for the Star Citizen telemetry tests: recorded moments, a replay and a fake game.

The moments in sc_telemetry_fixtures/ were cut from live field tests (Star Citizen 4.10.2, 2026-10-26 to
2026-10-28): one line per frame, {"t": unix time, "frame": the frame as JSON}. They hold ship and weapon instance
ids, seat names and a UEC balance, no player names. quantum_jump_5_0 is from Star Citizen 5.0 (PTU 5.0.205,
2026-12-18), every fourth frame: spooling, a jump of 112 seconds, the arrival and a tracked contract.
"""

import gzip
import json
import threading
from concurrent import futures
from os import path

import grpc
from google.protobuf.json_format import ParseDict

from services.sc_telemetry.handler import Handler
from services.sc_telemetry.schema import SERVICE, action_classes, message_classes

FIXTURES = path.join(path.dirname(__file__), "sc_telemetry_fixtures")
FLOAT_MAX = 3.4028234663852886e38
"""The game sends 3.4028235e38 for "no planet altitude", a hair above what ParseDict takes for a float."""


def load_frames(name: str) -> list[tuple[float, dict]]:
    with gzip.open(path.join(FIXTURES, f"{name}.gz"), "rt", encoding="utf-8") as handle:
        return [(row["t"], row["frame"]) for row in map(json.loads, handle)]


def replay(frames: list):
    handler = Handler()
    events, states = [], []
    for t, frame in frames:
        events.extend(handler.update(frame, t))
        states.append((t, handler.state))
    return handler, events, states


def ids(events) -> list[str]:
    return [event.type for event in events]


def _clamped(value):
    if isinstance(value, dict):
        return {key: _clamped(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_clamped(item) for item in value]
    if isinstance(value, float) and value > FLOAT_MAX:
        return FLOAT_MAX
    return value


def to_message(frame: dict):
    return ParseDict(_clamped(frame), message_classes()[1]())


class FakeGame:
    """A game on a free local port. It streams what `send` gets to every caller and keeps the stream open in
    between, like the game in its menus, until `close_stream` or `stop`. With `telemetry=False` it answers like a
    game without the service (a patch that renamed it). With a `passphrase` it refuses every call that does not
    bring it, as Star Citizen 5.0 does; `refused` counts those. It takes actions as 5.0 does: `actions` lists
    the names that came, `action_status` maps a name to the status it answers (OK without an entry)."""

    def __init__(self, telemetry: bool = True, passphrase: str | None = None) -> None:
        self.passphrase = passphrase
        self.refused = 0
        self.actions: list[str] = []
        self.action_status: dict[str, str] = {}
        self._frames: list[dict] = []
        self._new = threading.Condition()
        self._closed = False
        self.calls = 0
        self.server = grpc.server(futures.ThreadPoolExecutor(max_workers=4))
        if telemetry:
            request_cls, _ = message_classes()
            action_request_cls, _ = action_classes()
            handler = grpc.method_handlers_generic_handler(SERVICE, {
                "TriggerGameAction": grpc.unary_unary_rpc_method_handler(
                    self._action, request_deserializer=action_request_cls.FromString,
                    response_serializer=lambda message: message.SerializeToString()),
                "TelemetryStream": grpc.unary_stream_rpc_method_handler(
                    self._stream, request_deserializer=request_cls.FromString,
                    response_serializer=lambda message: message.SerializeToString())})
            self.server.add_generic_rpc_handlers((handler,))
        self.port = self.server.add_insecure_port("127.0.0.1:0")
        self.address = f"127.0.0.1:{self.port}"
        self.server.start()

    def send(self, *frames: dict) -> None:
        with self._new:
            self._frames.extend(frames)
            self._new.notify_all()

    def close_stream(self) -> None:
        with self._new:
            self._closed = True
            self._new.notify_all()

    def stop(self) -> None:
        self.close_stream()
        self.server.stop(0)

    def _check(self, context) -> None:
        if self.passphrase is not None:
            sent = dict(context.invocation_metadata()).get("authorization")
            if sent != f"Bearer {self.passphrase}":
                self.refused += 1
                context.abort(grpc.StatusCode.UNAUTHENTICATED, "Missing or wrong telemetry passphrase.")

    def _action(self, request, context):
        self._check(context)
        self.actions.append(request.action_name)
        _, response_cls = action_classes()
        status = self.action_status.get(request.action_name, "OK")
        return response_cls(status=f"TRIGGER_GAME_ACTION_STATUS_{status}")

    def _stream(self, request, context):
        self.calls += 1
        self._check(context)
        with self._new:
            sent = len(self._frames)  # a new caller gets what comes from now on
        while context.is_active():
            with self._new:
                while sent >= len(self._frames) and not self._closed and context.is_active():
                    self._new.wait(0.1)
                if self._closed or not context.is_active():
                    return
                frames = self._frames[sent:]
                sent = len(self._frames)
            for frame in frames:
                yield to_message(frame)
