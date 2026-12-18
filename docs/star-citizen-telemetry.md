# Star Citizen telemetry

Star Citizen (4.10.2 and later) has a local, read-only gRPC server for its own telemetry. Core reads it
(`services/sc_telemetry`) and hands the ship's and the pilot's state to skills through `self.wingman.sc_telemetry`.
Star Citizen Events reacts to it, next to the game log, and its `star_citizen_status` tool answers about the ship
and the pilot.

The schema, the rules for the quirks of the stream and the field test come from Mallachi's Star Citizen Telemetry
skill. His full report (every field, the warning lights, the quirks, what the API lacks):
https://github.com/Diftic/wingman-skills/blob/feat/sc-telemetry/sc_telemetry/TELEMETRY_REPORT.md

## How the game exposes it

| | |
|---|---|
| Server | `127.0.0.1:2942`, gRPC over HTTP/2, insecure. Core connects to loopback only and sends nothing but the empty request, plus the passphrase 5.0 asks for (below). |
| Service | `sc.game.telemetry.v1.GameTelemetryService`, server-streaming RPC `TelemetryStream` (`services/sc_telemetry/sc_telemetry.proto`) |
| Rate | about 17 frames a second (20 in 5.0), after the player has spawned. None in menus or while loading. |
| Switch | `GRPC_CLIENT_SERVER_ENABLED=true` in the environment of `StarCitizen.exe` (undocumented, CIG's own) |
| Proof | `Game.log` gets `Service 'sc.game.telemetry.v1.GameTelemetryService' registered` |

On Windows the game inherits the variable from the RSI Launcher, which reads the user environment when it starts.
The setting (Settings > Star Citizen > Star Citizen telemetry) sets the user variable when it is on and removes it
when it is off, but only if Wingman set it: a variable set by hand stays. Either way the launcher must be quit
completely (tray icon too) and started again.

## Star Citizen 5.0

Seen live on PTU 5.0.205 (2026-12-18). Before that build the 5.0 PTU did not serve telemetry at all.

- **Passphrase.** Every call needs the header `authorization: Bearer <passphrase>`; without it the game answers
  `UNAUTHENTICATED`, and after five quick failures `RESOURCE_EXHAUSTED`. The game makes the passphrase on its
  first launch, shows it under Options > Comms, FOIP, VR & Head Tracking (with a Regenerate button, which also
  cuts open streams) and saves it in the profile: `<game folder>/<LIVE|PTU>/user/client/0/Profiles/default/
  attributes.xml`, attribute `GameTelemetryPassphrase`. Core reads it there (`passphrase.py`), so the user types
  nothing; it needs the Star Citizen folder from the settings. A refused passphrase is not sent again for a
  minute, unless the profile holds a new one. The status stays `waiting`, with the reason in its detail.
- **Switch.** The Options menu has "Game Telemetry" (the cvar `server.game.telemetry.enabled`); the variable
  `GRPC_CLIENT_SERVER_ENABLED=true` still starts the server at launch.
- **New in the state** (`None` on an older game): `vehicle.hull` (0 to 1), `vehicle.shields` (`level`, and
  `faces`: one on a small ship, four on a larger one), `vehicle.master_mode`, `vehicle.quantum` (state, spool,
  calibration, time and distance left while traveling), `vehicle.doors`, `instruments.quantum_fuel`,
  `player.location` (names from the system down, jurisdiction, armistice), `player.contract` (the tracked
  contract and its current objective), `player.operator_mode`, `player.crime_stat` and `game` (front end,
  loading, in game).
- **A jump** is read from the quantum drive's own state. The warning lights are only the fallback for an older
  game: in 5.0 THR is nominal for most of a jump.
- **Not in the stream:** weapon fire, ammunition, heat, the target, where a hit came from, and passing out from
  g-forces. Guns fired for minutes without one field changing. The quantum destination stayed empty.
- **Actions.** 5.0 also has `TriggerGameAction` and `ListTriggerableActions` (191 actions: lights, doors, gear,
  power, flight assists ...). Core does not call them. Notes for whoever builds on them: `OK` means accepted,
  not done (confirm from the state); ship actions answer `MAP_INACTIVE` unless the player sits in a seat; a
  second call within the debounce time answers `RATE_LIMITED`.

## The four categories

What the stream tells is sorted by what the Wingman does with it (the field plan, 2026-12-10):

| Category | Meaning | Where |
|---|---|---|
| Critical | Interrupts: the ship or the pilot is in danger | Events with `category == "critical"` (hull nearly gone, shields down, hits, a lock, collision warning, power or engines off, fuel low, health or oxygen low, down). Star Citizen Events says them before what waits. |
| Must know | A change worth a remark | Every other event (`"must"`): landing, gear, quantum mode, a jump, a new ship, countermeasures, body needs, the wallet |
| Should know | Changes how a command is carried out | The state: gear, doors, lights, landed, power per system, master mode, seated or not, armistice |
| Nice to know | Told when asked | The state: place, fuel, speed, hull and shield level, the contract, the wallet, vitals |

## What Core does with it

| File | Role |
|---|---|
| `service.py` | One reader for the process, the status for the client, events to every subscriber on its own queue |
| `reader.py` | The gRPC stream in its own thread; reconnects every few seconds, stops at once |
| `schema.py`, `schema.desc` | The message classes, built at runtime from the descriptor set (no generated `_pb2` code) |
| `normalize.py` | A frame to a flat state. Missing fields read as defaults; a value a newer game sends is kept as `unknown_<n>`; a part that cannot be read is left out, not the frame |
| `handler.py` | Smoothing, debouncing and the events, with the quirks from the field test |
| `events.py` | The event list, the report wording and a suggested cooldown per event |
| `health.py` | Whether a running game has telemetry, from its `Game.log` |
| `passphrase.py` | The passphrase Star Citizen 5.0 asks for, from the game's profile |
| `windows_env.py` | The Windows user variable (the only OS code) |

The status the client shows: `off`, `waiting` (nothing answers, or 5.0 refuses the passphrase: see the detail), `game_without_telemetry` (the game runs, its log has
no telemetry line: restart the launcher), `connected` (menus, loading), `live`, `incompatible` (the game answers in
a shape Wingman does not know: a game patch changed it) and `unavailable` (this build cannot read gRPC).

## Testing without the game

`scripts/sc_telemetry_fake.py` is a fake game on `127.0.0.1:2942`: it flies a short session (power on, take off,
a lock, hits, shields down, a quantum jump, a reward, low fuel, landing, going down, a respawn) at 17 frames a
second. Say you play Star Citizen and switch telemetry on in Settings > Star Citizen, then:

```bash
python scripts/sc_telemetry_fake.py                # telemetry alone
python scripts/sc_telemetry_fake.py --with-gamelog # and the game log, both sources at once
python scripts/sc_telemetry_fake.py --replay tests/star_citizen/sc_telemetry_fixtures/combat_2026-10-28.jsonl.gz
```

With `--with-gamelog` set the game folder to `~/SC-Fake`. The game log then reports the reward, the low fuel and
going down at the same moments as the telemetry: Star Citizen Events says each once, from the source picked in its
settings. `scripts/sc_gamelog_fake.py` plays the game log alone.

## Linux

Everything but the Windows variable is plain Python. Under Wine or Proton the game's sockets are the host's, so the
stream on `127.0.0.1:2942` should reach a native Wingman unchanged. **Not verified on Linux yet.**

1. Start the game with the variable: Lutris > Configure > System options > Environment variables
   `GRPC_CLIENT_SERVER_ENABLED` = `true`, or Steam launch options `GRPC_CLIENT_SERVER_ENABLED=true %command%`.
2. Check `Game.log` for the "registered" line, then `ss -ltn | grep 2942` on the host.
3. If the port is open, Settings > Star Citizen shows the telemetry as live once you have spawned.
4. If the port is only open inside the Wine prefix: run Wingman in the same prefix, or forward the port.
