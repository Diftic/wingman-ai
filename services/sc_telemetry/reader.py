"""The connection to the game: one TelemetryStream call in its own thread, reconnecting until stopped.

No interpretation here. Every message goes to `on_message(message)` and every change of the connection to
`on_state(state, detail)`. States: `waiting` (nothing listens on the port: the game is not running or runs without
telemetry), `connected` (the stream is open, no frames yet: menus or loading), `live`, `incompatible` (the game
answers, but not in the shape the schema knows: a game patch changed it), `refused` (Star Citizen 5.0 answers, but
wants its telemetry passphrase and did not get the right one), `stopped`.

Read-only and loopback only: the request is empty, and nothing else is ever sent to the game but the passphrase the
game itself made (services/sc_telemetry/passphrase.py), as the `authorization` header 5.0 asks for.
"""
from __future__ import annotations

import threading
import time
from collections.abc import Callable

import grpc

from services.sc_telemetry.schema import STREAM_METHOD, message_classes

ADDRESS = "127.0.0.1:2942"
CONNECT_TIMEOUT_S = 2.0
RETRY_S = (1.0, 2.0, 3.0, 5.0)
"""Waits between attempts. Loopback connects are cheap, and the user asks about the ship right after spawning."""
JOIN_TIMEOUT_S = 5.0
REFUSED_RETRY_S = 60.0
"""After the game refused a passphrase, the same one is not sent again for this long. The game locks telemetry after
five quick failures, so a wrong passphrase must never be retried at the pace of the reconnects. A new passphrase
(the player pressed Regenerate, or the game made its first one) is tried at once."""
LOCKED_RETRY_S = 60.0
"""The game answered RESOURCE_EXHAUSTED: too many failed attempts, by Wingman or another program."""

WAITING = "waiting"
CONNECTED = "connected"
LIVE = "live"
INCOMPATIBLE = "incompatible"
REFUSED = "refused"
STOPPED = "stopped"

NO_PASSPHRASE = "no_passphrase"
WRONG_PASSPHRASE = "wrong_passphrase"
LOCKED = "locked"
"""The detail of `refused`: Core found no passphrase to send, the game did not take the one it sent, or the game
locked telemetry after too many failed attempts."""

# The game answered, but the call does not fit: a renamed service or method, or messages that do not decode.
INCOMPATIBLE_CODES = frozenset({
    grpc.StatusCode.UNIMPLEMENTED,
    grpc.StatusCode.INTERNAL,
    grpc.StatusCode.UNKNOWN,
    grpc.StatusCode.DATA_LOSS,
    grpc.StatusCode.INVALID_ARGUMENT,
    grpc.StatusCode.FAILED_PRECONDITION,
})


class TelemetryReader:
    def __init__(
        self,
        on_message: Callable[[object], None],
        on_state: Callable[[str, str | None], None],
        on_error: Callable[[Exception], None],
        address: str = ADDRESS,
        passphrase: Callable[[], str | None] = lambda: None,
    ) -> None:
        host, _, port = address.rpartition(":")
        if host != "127.0.0.1" or not port.isdigit():
            raise ValueError("telemetry is read from loopback only")
        self._on_message, self._on_state, self._on_error = on_message, on_state, on_error
        self._address = address
        self._passphrase = passphrase
        self._refused: tuple[str | None, float] | None = None
        """(the passphrase the game refused, when). None once a call went through."""
        self._locked_at: float | None = None
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._channel: grpc.Channel | None = None
        self._thread: threading.Thread | None = None
        self._state = ""

    @property
    def alive(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self) -> None:
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="sc-telemetry", daemon=True)
        self._thread.start()

    def stop(self) -> bool:
        """Stop and wait for the thread. True when it ended in time."""
        self._stop.set()
        with self._lock:
            channel = self._channel
        if channel is not None:
            # Ends the open call at once, also while the game sends nothing (menus): the frame loop would
            # otherwise wait for the next frame. Channel.close() may be called from any thread.
            channel.close()
        if self._thread is None:
            return True
        self._thread.join(JOIN_TIMEOUT_S)
        return not self._thread.is_alive()

    def _to(self, state: str, detail: str | None = None) -> None:
        if state != self._state or state in (INCOMPATIBLE, REFUSED):
            self._state = state
            self._on_state(state, detail)

    def _run(self) -> None:
        request_cls, response_cls = message_classes()
        attempt = 0
        while not self._stop.is_set():
            secret = self._secret()
            if self._held_back(secret):
                self._stop.wait(RETRY_S[-1])
                continue
            channel = grpc.insecure_channel(self._address)
            with self._lock:
                self._channel = channel
            try:
                if self._stop.is_set():
                    break
                if self._connect(channel):
                    attempt = 0
                    self._stream(channel, request_cls, response_cls, secret)
            except grpc.RpcError as error:
                if self._stop.is_set():
                    break
                code = error.code()
                if code == grpc.StatusCode.UNAUTHENTICATED:
                    self._refused = (secret, time.monotonic())
                    self._to(REFUSED, WRONG_PASSPHRASE if secret else NO_PASSPHRASE)
                elif code == grpc.StatusCode.RESOURCE_EXHAUSTED:
                    self._locked_at = time.monotonic()
                    self._to(REFUSED, LOCKED)
                elif code in INCOMPATIBLE_CODES:
                    self._to(INCOMPATIBLE, f"{code.name}: {error.details()}")
                else:
                    self._to(WAITING)
            except Exception as error:  # noqa: BLE001 - the reader outlives anything and reconnects
                if self._stop.is_set():
                    break
                self._to(INCOMPATIBLE, f"{type(error).__name__}: {error}")
            finally:
                with self._lock:
                    self._channel = None
                channel.close()
            self._stop.wait(RETRY_S[min(attempt, len(RETRY_S) - 1)])
            attempt += 1
        self._to(STOPPED)

    def _secret(self) -> str | None:
        try:
            return self._passphrase() or None
        except Exception as error:  # noqa: BLE001 - a profile that cannot be read is a missing passphrase
            self._on_error(error)
            return None

    def _held_back(self, secret: str | None) -> bool:
        """True while a call would only repeat a failure the game counts."""
        now = time.monotonic()
        if self._locked_at is not None:
            if now - self._locked_at < LOCKED_RETRY_S:
                return True
            self._locked_at = None
        if self._refused is not None:
            refused, at = self._refused
            if secret == refused and now - at < REFUSED_RETRY_S:
                return True
        return False

    def _connect(self, channel: grpc.Channel) -> bool:
        """A call is lazy: only a ready channel proves the game listens."""
        try:
            grpc.channel_ready_future(channel).result(timeout=CONNECT_TIMEOUT_S)
        except grpc.FutureTimeoutError:
            if not self._stop.is_set():
                self._to(WAITING)
            return False
        return not self._stop.is_set()

    def _stream(self, channel: grpc.Channel, request_cls: type, response_cls: type,
                secret: str | None = None) -> None:
        stream = channel.unary_stream(
            STREAM_METHOD,
            request_serializer=lambda request: request.SerializeToString(),
            response_deserializer=response_cls.FromString,
        )
        # A game before 5.0 asks for nothing and ignores the header.
        metadata = (("authorization", f"Bearer {secret}"),) if secret else None
        call = stream(request_cls(), wait_for_ready=False, metadata=metadata)
        if self._stop.is_set():  # stop() may have run before the channel had the call
            call.cancel()
            return
        self._to(CONNECTED)
        for message in call:
            if self._stop.is_set():
                return
            self._refused = None
            self._to(LIVE)
            try:
                self._on_message(message)
            except Exception as error:  # noqa: BLE001 - one bad frame, not a lost stream
                self._on_error(error)
        if not self._stop.is_set():
            self._to(WAITING)  # the game closed the stream: it quit or went back to the menu
