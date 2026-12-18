"""The telemetry passphrase Star Citizen 5.0 asks for.

From 5.0 on the game refuses every telemetry call without `authorization: Bearer <passphrase>`. It makes the
passphrase itself on the first launch (three words joined by "-"), shows it under Options > Comms, FOIP, VR & Head
Tracking, and saves it in the player's profile, which is where Core reads it: nobody has to type it in.

The passphrase is a secret between the game and the programs on this computer: it is never logged and only ever
sent to the game on loopback.
"""
from __future__ import annotations

import re
from pathlib import Path

PROFILE = ("user", "client", "0", "Profiles", "default", "attributes.xml")
PROFILE_BYTES = 1_000_000
_ATTRIBUTE = re.compile(rb'name="GameTelemetryPassphrase"\s+value="([^"]*)"')
_VALID = re.compile(r"[A-Za-z0-9_-]{1,128}")
"""What may go into the header; anything else in the file is not a passphrase the game made."""


def _written(file: Path) -> float:
    try:
        return file.stat().st_mtime
    except OSError:
        return 0.0


def _from_profile(profile: Path) -> str | None:
    try:
        with profile.open("rb") as handle:
            found = _ATTRIBUTE.search(handle.read(PROFILE_BYTES))
    except OSError:
        return None
    if not found:
        return None
    value = found.group(1).decode("utf-8", "replace")
    return value if _VALID.fullmatch(value) else None


def read_passphrase(game_path: str, environments: tuple[str, ...]) -> str | None:
    """The passphrase of the game that runs now: of the environment (LIVE, PTU, ...) whose Game.log was written
    last. None when the folder is not known or no profile holds one (a game before 5.0, or 5.0 never started)."""
    if not game_path:
        return None
    found: list[tuple[float, str]] = []
    for environment in environments:
        folder = Path(game_path) / environment
        passphrase = _from_profile(folder.joinpath(*PROFILE))
        if passphrase:
            found.append((_written(folder / "Game.log"), passphrase))
    return max(found)[1] if found else None
