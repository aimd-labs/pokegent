# Optional local addons

There are exactly three optional addons:

* `pokegent/dashboard/stream` captures the emulator picture and sound. It serves `/frame.png`,
  `/ws/frames`, and `/ws/audio` (PCM signed 16-bit little-endian, stereo, 32,768 Hz).
  The audio path is a bounded ring buffer; slow WebSocket clients cause drops, never game-loop
  backpressure. It also has `/health`; it does not serve dashboard or telemetry routes.
* `pokegent/dashboard` serves only the operator/public HTML, telemetry, decision history, and a small
  WebAudio player. Its page consumes picture and sound from the separately-owned stream listener;
  it has no `/frame.png`, `/screenshot`, `/ws/audio`, or frame hub. It contains no Nintendo or
  third-party sprite assets.
* `addons/system_one` is the optional decision provider; its hybrid decider lives in `addons/system_one/hybrid.py`.

System One chooses among already-built options; it does not build them and cannot make play stop
when it has no answer. The core package always offers bounded controller primitives in a
controllable field frame (`tap:up/down/left/right/a/b/start/select`), so disabling this addon still
leaves walking, talking, field-move use and menu entry available. See
[System One endpoints and model switching](system-one.md).

Enable the services on separate loopback ports:

```sh
pokegent run --state path/to/run.state --stream-port 19700 --dashboard-port 19701
```

`--viewer-port 19700` remains a one-release compatibility alias that enables both surfaces on
one port. YAML can use `stream:` and `dashboard:` sections with `enabled: true` and a port from
`19700` through `19799`. All addon listeners bind `127.0.0.1`; remote binds and public tunnels
are deliberately unsupported. `--viewer-port` is deprecated; `--viewer-host` and
`--viewer-allow-remote` have been removed. If only `dashboard` is enabled, it starts a separate
stream listener on the adjacent loopback port when available, and otherwise the page says
`stream off`.

When the dashboard and stream use separate ports, the stream accepts browser media requests only
from the exact paired dashboard origins `http://127.0.0.1:<dashboard-port>` and
`http://localhost:<dashboard-port>`. It returns the matching `Access-Control-Allow-Origin` and
`Cross-Origin-Resource-Policy: same-site` headers for those origins; foreign origins remain
blocked. This is a narrow local pairing, not general CORS.

decider. It is an operator-only route on the local loopback dashboard, for the person who owns the
run; it is not part of any public surface. `/telemetry`, `/agent/live`, and `/ws` are the public
dashboard surface. Do not expose either listener through a tunnel or proxy.

Public telemetry's `pokegent.decision` (also `pokejev.decision`) includes `decided_by`:
`"system1"` or `"agent"` for an accepted hybrid decision, otherwise `null` (including
non-hybrid runs and decisions still being considered). `awaiting_agent` is a boolean,
true only while a hybrid escalation is waiting for the agent's choice; it is false
after the call returns or the run stops. A non-escalated override window does not
set it. Existing `source` and `source_label` fields retain their meanings.

The old upstream REST server and its mutable `/action`, `/save`, `/load`, and `/control` API are
removed. The run interface remains read-only, and the external `/screenshot` contract is unchanged.
The one-release compatibility implementation in `addons/runtime.py` is the only addon listener
that mounts `/screenshot`; explicit stream and dashboard listeners do not expose it. The additive
opt-in `GET /capture` route (`capture-evidence/1`, see
[contracts](contracts.md#21-capture-evidence1-additive-an-optional-game-image-bound-to-one-decision))
is not part of the addon listener and never changes the `/screenshot` contract.

Public telemetry's `state.player` contains `name`, `trainer_id` (the public 16-bit
ID only), `money`, and `play_time` (`hours`, `minutes`, `seconds`). The reader uses
the selected ROM profile and relocated save-block pointers: name uses the existing
Gen-3 text decoder, ID and clock come from SaveBlock2, and SaveBlock1 money is XOR
decrypted with SaveBlock2's 32-bit encryption key. The clock comes from RAM, not
wall time; its valid range is 0–999 hours and 0–59 minutes/seconds.
`state.pokedex` contains `seen` and `caught`, counting the national dex flags in
SaveBlock2 (dex numbers 1–386, excluding unused bits). These fields are explicit
public whitelists; secret trainer ID and individual dex flags are never forwarded.

Unavailable values are `null`, including invalid/unreadable save blocks and the
intro's cleared save blocks before a trainer name exists. An unreadable or invalid
clock alone yields `play_time: null`; it does not invalidate action state. Zero is
a readable value once the trainer exists. Existing party, badge, map, position and
battle fields retain their shapes. No ROM, save or extracted game data is needed
for `tests/test_public_trainer_card.py`.

Layout and clock bounds are documented by the profile's pinned interoperability
reference: [SaveBlock2](https://github.com/pret/pokefirered/blob/037335f4c725d7c9aecdac87066f2002b4bd7e14/include/global.h),
[clock](https://github.com/pret/pokefirered/blob/037335f4c725d7c9aecdac87066f2002b4bd7e14/src/play_time.c),
and [national dex counting](https://github.com/pret/pokefirered/blob/037335f4c725d7c9aecdac87066f2002b4bd7e14/src/pokedex.c).

Public `state.party[].species_id` and `state.battle.enemy.species_id` retain their
legacy meaning: an internal FireRed species ID only in the range 1–251, otherwise
`null` (also `null` for party eggs). They are not general national dex numbers.
Both objects now also expose `national_dex` (`int | null`), the national number
1–386 used for sprite lookup, including Gen-3 species whose internal IDs differ.
This value is read from the user's ROM table, validated and cached in memory;
missing or invalid tables, reserved internal slots, unknown species and party
eggs yield `null`. Consumers should use `national_dex` for sprites and keep an
unknown placeholder when it is `null`. Battle catch facts likewise compare
national numbers with objective `dex_owned` probes and Pokédex flags; without
that mapping, wanted/new/seen facts remain unknown. No legality is inferred.

The table layout and species-minus-one indexing come from
[pret pokemon.c](https://github.com/pret/pokefirered/blob/037335f4/src/pokemon.c#L512).
Legacy Unown slots lie outside the real national dex range in
[pret pokedex.h](https://github.com/pret/pokefirered/blob/037335f4/include/constants/pokedex.h#L395);
they are excluded from the public number rather than treated as Gen-3 species.
