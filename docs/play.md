# Play with your agent

`pokegent play` sets up once, goes on with the game you played last (or starts a new one) and runs
the agent bridge. You choose who decides: a model endpoint, an MCP harness, or your own code.

Pokegent is alpha. Read [what is tested](../README.md#tested-combinations) before you rely on it.

## Install

You need:

- Linux x86_64. On Windows, use WSL. The emulator binding has no Windows build.
- `python3.11` or [uv](https://docs.astral.sh/uv/), and `curl`.
- Your own legally obtained FireRed (USA, Rev 0) ROM, kept outside the checkout.

```sh
git clone https://github.com/aimd-labs/pokegent.git
cd pokegent
bash tools/install.sh
~/.pokegent/bin/pokegent play --rom /path/to/your/firered.gba
```

`tools/install.sh` needs no root. It creates a Python environment, downloads pinned and
hash-checked mGBA artifacts, installs this checkout (keep it, the install is editable) and writes
the launcher `~/.pokegent/bin/pokegent`. `POKEGENT_HOME` changes the directory. You can run the
script again; finished steps are kept. It does not install host libraries. If mGBA does not load,
see [native mGBA setup](getting-started/native-install.md). The tested native combination is in
the README table; the script does not extend it to other distributions.

In the rest of this page, `pokegent` means that launcher.

The first run generates private game data from your ROM. It needs the network once. The ROM path
is remembered, so later `pokegent play` needs no `--rom`.

Without `--model`, `play` waits for your agent on port 19760. Pick one of the ways below.

## (a) A model endpoint

```sh
# A local OpenAI-compatible server (Ollama, LM Studio, vLLM, llama.cpp, ...)
pokegent play --model <model-name> --base-url http://127.0.0.1:11434/v1

# A hosted OpenAI-compatible API
export POKEGENT_API_KEY=...
pokegent play --model <model-name> --base-url https://<host>/v1

# The Anthropic Messages API
export ANTHROPIC_API_KEY=...
pokegent play --model <model-id> --base-url https://api.anthropic.com \
  --api-key-env ANTHROPIC_API_KEY
```

- `--goal "beat Brock"` says in your own words what to do in this run. It stays in every prompt.
- `--base-url` has no default, because game state is sent there. Hosted APIs may cost money.
- The URL is used with `/v1` (added if missing), then `/chat/completions`. The host
  `api.anthropic.com` gets `/v1/messages` instead. Other URL layouts are not supported.
- The key is read from the variable named by `--api-key-env` (default `POKEGENT_API_KEY`). It is
  refused over plain `http` to a host other than your own machine.
- `--model-extra '{"temperature": 0.3}'` adds request fields. A `null` value removes a default
  field, for example `'{"max_tokens": null}'`. The default `max_tokens` is 8192.

The built-in player sends text, plus the screenshot when no typed option fits the screen. A model
that refuses pictures gets text only from then on. Each turn is one request with the guide,
its notebook, its last 12 actions and the current decision. The notebook is
`notes.txt` in the folder of the game. After four answers that name no offered option, the player stops and the
run ends and saves.

## (b) An MCP harness

Start `pokegent play` in one terminal. Then register `pokegent mcp` as a stdio server in your
harness. Use an absolute path; many harnesses do not expand `~`.

```json
{
  "mcpServers": {
    "pokegent": {
      "command": "/home/<you>/.pokegent/bin/pokegent",
      "args": ["mcp"]
    }
  }
}
```

For a harness on Windows with the game in WSL:

```json
{
  "mcpServers": {
    "pokegent": {
      "command": "wsl",
      "args": ["-e", "/home/<you>/.pokegent/bin/pokegent", "mcp"]
    }
  }
}
```

The name and place of the config file depend on your harness. For a port other than 19760, use
`"args": ["mcp", "--port", "19761"]` and start `play` with the same `--port`.

The tools are:

| Tool | What it does |
| --- | --- |
| `observe` | The open decision. `all: true` also lists hidden legal options. |
| `act` | `frame` and `option`. Returns the verified result and the next decision. |
| `set_objective` | `kind`, optional `target`, `why`, `success_probes`. |
| `clear_objective` | Removes the objective. |
| `briefing` | Party, bag, badges, position and progress. |
| `screenshot` | The screen as a PNG image. |
| `save` | `name`. Keeps this moment, while a decision is open. |
| `interrupt` | Stops the running action. With `end_run`, while a decision is open: ends the run and saves. |

The server sends the playing guide as its instructions. It holds no game state, so you can start
it before the game and restart the game under it.

## (c) Shell commands or HTTP

A harness with only a shell uses `pokegent agent`. It has the same tools.

```sh
pokegent agent guide                        # read this first
pokegent agent observe                      # add --all for hidden legal options
pokegent agent act external-42 tile:12:0    # frame id, option id
pokegent agent objective reach map=Route1 --why "head north"
pokegent agent clear_objective
pokegent agent briefing
pokegent agent screenshot screen.png
pokegent agent save "before brock"
pokegent agent interrupt            # --end-run: end the run while a decision is open
```

`--port` goes before the subcommand: `pokegent agent --port 19761 observe`. The command exits
with code 1 if the request is refused or no run answers. `--player NAME` or the variable
`POKEGENT_PLAYER` says who plays, for `pokegent runs`; MCP harnesses and the built-in player say it
themselves.

From any language, use HTTP on `127.0.0.1`. See [`/act` and `detail=agent`](server.md#act-one-call-per-decision).

```sh
curl 'http://127.0.0.1:19760/frame?detail=agent&wait=25'
curl -H 'Content-Type: application/json' http://127.0.0.1:19760/act \
  -d '{"frame_id":"external-42","option_id":"tile:12:0","detail":"agent","wait":25}'
```

`observe`, `act` and the built-in player page through text that offers nothing to decide. Plain
HTTP does not: your client chooses each of those single options itself.

## What the agent sees

This is the text from `observe` (all values here are made up):

```text
frame: external-42
scene: field.free
last: tile:12:8: applied, verified
objective: Reach Route 1. Why: head north
map: Pallet Town
party: ["CHARMANDER Lv7 22/24 HP"]
also_accepted: {"tile:x:y":"walk to any reachable tile of this map"}
route: {"next":"Walk to 12,0","option":"tile:12:0"}
map_view (x from 8, y at the left; @ you, . floor, # blocked, " tall grass, ~ water, v^<> one-way ledge, D door or exit, P person, i item, o obstacle, s sign):
    890123456
  4 ####..###
  5 #......##
  6 ....s....
  7 .P.......
  8 ....@....
controls: {"position":[12,8],"facing":"N","ahead":{"N":"walk","S":"walk","W":"walk","E":"walk"}}
options:
tile:12:0 - Walk to 12,0 | route
sign:0 - Read the sign at 12,6 | 2 steps
steps and buttons: ctl:walk:N:1|4  ctl:face:S|W|E  ctl:press:a|b|start
flags: route = the next route step
```

- The digits above the map are the last digit of each x. The numbers on the left are y. Here `@`
  is at x 12, y 8.
- `last` is the checked result of your previous action.
- `ctl:walk:N:1|4` stands for the two ids `ctl:walk:N:1` and `ctl:walk:N:4`.
- `text:` is dialog that was paged through for you.
- `on the screen:` (menus and other non-field, non-battle screens) is the text of the picture, read
  with the game's own fonts: `▶` is the cursor, `▷` a menu behind it, `�` a shape that cannot be
  read. Labels drawn as pictures are missing; take a screenshot if they matter.
- Facts that are false, empty or missing are left out.
- On battle, dialog and menu screens each option carries a full sentence of what it does.
- `Since your last action:` lists text that was paged through for you.

## How it acts

Answer with one offered id and the frame id you saw. A stale frame or an unknown id is refused
and nothing is pressed; the reply contains the frame that is open now.

| Id | Meaning |
| --- | --- |
| Listed ids (`sign:0`, `talk:3`, `warp:...`, `move:1`, `yes`, ...) | Do that one thing. Copy the id exactly. |
| `tile:x:y` | Walk to any reachable tile of this map. Valid although not listed, like the next rows, on frames that show it under `also_accepted`. |
| `item:<name>[:<party member>]` | Use something from the bag in the overworld: `item:Escape Rope`, `item:Moon Stone:CLEFAIRY`, `item:Leppa Berry:PIDGEY:Gust`, `item:HM01:PARAS` (teach a move; name the one to forget when all four are taken, `item:HM01:PARAS:Scratch`). Medicine is also listed while somebody needs it. |
| `quantity:<n>` | Any amount when the game asks how many: buy, sell, toss. |
| `name:<TEXT>` | Type any name the keyboard allows: you, the rival, a nickname. |
| `menu:<box>:<place>`, `box:<n>`, `move:<id>:<box>`, `place:<box>:<place>` | In the Pokémon storage: open a Pokémon's own menu (summary, mark, release), show a box, move a Pokémon to a box, put down the carried one. Places count from 1, box 0 is the party. |
| `withdraw_item:<item>:<n>`, `deposit_item:<item>:<n>` | In your own PC: move any amount of an item. |
| `teach:<TM or HM>` | From START: teach a move from the TM CASE. |
| `ctl:*` | Plain controls in the overworld: walk, turn, press a button, use a field move. |
| `pick:<n>` | Choose row n of the open menu: the cursor is moved there and A pressed on the proven row (open mode). |
| `key:a`, `key:b`, `key:up`, `key:down`, `key:left`, `key:right`, `key:start`, `key:select`, `key:wait` | Buttons on menus, dialogs and other settled non-overworld screens (open mode). |

An objective is a signpost, not a limit. It marks the next route step and adds a `route` line. In
open mode it does not remove options. Kinds are `reach`, `talk`, `fight`, `collect`, `shop`,
`heal`, `train`, `dex`, `team-prep` and `hold`; see the [objective format](objective-file.md).
`route.option` is always the next real action, up to the nurse, the clerk or the grass; `blocked` and
`later` name what stands in the way. When the story has to go on before the way opens, the route leads
to what opens it: `why` names the obstacle and what has to be done, read from the game's scripts, and
`first` the next of these things. A step that just failed is not suggested again until something
changed. A name is enough for a target: `pokegent agent objective talk Professor Oak`.
When an objective is done, `play` clears it and keeps going.

## Open mode

`pokegent play` turns `field.open` on. In open mode:

- Every door, map edge, person, item, obstacle and sign of the map is an option, and any tile is
  one `tile:x:y` away. Nothing is ranked away because of the objective.
- Settled menu, dialog and unrecognized screens offer the `key:*` buttons next to the typed
  options.
- Every readable row of the menu you see is one option, `pick:<n>`.
- You are asked only when the screen has finished drawing.
- **Nothing the runner cannot solve ends the run.** A screen that stays busy, a defect in one
  option builder or repeated mistakes hand the screen to you with the buttons and a `trouble`
  note. Turning in circles adds a `without_progress` note. The run still stops when the game's
  memory is unreadable or no agent answers.
- Yes/no prompts whose meaning is unknown are offered instead of pausing the run.
- **Irreversible choices are allowed.** YES to release, toss, overwrite or similar prompts is a
  typed option flagged `irreversible`. So are other choices that cannot be undone, such as
  forgetting a move or taking a fossil. Choosing one is your decision; there is no second
  question. Text with nothing to choose is never paged through into such an answer.
- `key:a` is left out while a yes/no question is open or cannot be ruled out, or while an
  irreversible typed option is on screen. Answer with the typed option.
- The starter's confirmation says in its text that it cannot be undone, but it may not carry the
  `irreversible` flag. Read the option text.

To turn it off, edit `~/.pokegent/pokegent.yaml` and restart:

```yaml
field:
  open: false
```

With it off there is no `tile:x:y` and no `key:*`, the objective can hide options, YES to a
destructive prompt is blocked, and an unreadable or unknown prompt pauses the run. `play` writes
this file only when it is missing; your edits stay.

## Games and saves

A game is one playthrough with a name. It has its own saves, objective and notebook, and games never
mix. The first one is called `main`.

```sh
pokegent play                                  # go on with the game played last
pokegent play --new-game --game nuzlocke       # start another one; the others stay
pokegent play --game main                      # switch back
pokegent saves                                 # games and saves with place, badges and clock
pokegent play --from "before brock"            # go back to a save of this game
pokegent play --from "before brock" --game second-try   # a copy: play on from there as a new game
```

- The player names a save while it plays: the tool `save`, `pokegent agent save "before brock"` or
  `POST /save`. The game goes on where it was.
- Without being asked, every run keeps its end and a savestate every 50 iterations (the newest 5).
  `play` goes on from the newest of all of them. It does not use the in-game SAVE.
- `--from` takes a name from `pokegent saves`, or from `pokegent saves --all`, which also lists the
  automatic ones. `<game>/<save>` takes a save of another game. Going back in the same game renames
  its `objective.json` and `notes.txt` (`….old`), because they belong to the later plan.
- `pokegent play --state path/to.state` starts from any savestate and only reads it.
- Stop with Ctrl+C in the `play` terminal, once. The run saves its end. You can also
  end it with `interrupt --end-run` (MCP: `end_run: true`) while a decision is open.
- Nothing is deleted for you. `pokegent saves --tidy` deletes the automatic checkpoints of finished
  runs; named saves, the end of every run and each game's newest run stay.
- `--max-steps` (default 1000000) ends the run after that many iterations.

## Who played how well

`pokegent runs` lists every run: the player, time, decisions, failed actions, fights and the badges
won with the time they took. With more than one player it adds a sum for each, so you can compare
models. `--json` gives the same for a program.

The numbers come from the [run ledger](run-ledger.md) `~/.pokegent/ledger.sqlite3`. `play` and `runs`
fill it from the run folders, also after a crash. You can delete it at any time; it is built again.
A model is not a fair test after one run: start both from the same save and play more than once.

## Files

Everything is under `~/.pokegent` (`--home` or `POKEGENT_HOME` changes it):

| Path | Content |
| --- | --- |
| `games/<game>/runs/<UTC time>/final.state` | Savestate written when a run ends. |
| `games/<game>/runs/<UTC time>/saves/` | The saves with a name. |
| `games/<game>/runs/<UTC time>/checkpoints/` | The automatic savestates. |
| `games/<game>/runs/<UTC time>/journal.jsonl` | New badges, key items, places and saves, as they happen. |
| `games/<game>/runs/<UTC time>/events.jsonl`, `summary.json` | What happened and why the run stopped. |
| `games/<game>/objective.json`, `notes.txt` | Objective and the built-in player's notebook. |
| `ledger.sqlite3` | The runs in numbers. |
| `pokegent.yaml`, `play.json` | Settings, the remembered ROM path and the game played last. |
| `data/`, `cache/` | Private game data. |

To watch a run, let another program read the bridge and these files; see
[watching a run](contracts.md#15-watching-a-run-read-only). `--realtime` runs the game at 60 fps.

## Troubleshooting

| Message or symptom | What to do |
| --- | --- |
| `no ROM given` / `ROM not found` | Pass `--rom /path/to/firered.gba`. |
| `the mGBA backend does not load` | On Windows, run `play` inside WSL. On Linux, see [native setup](getting-started/native-install.md) for missing host libraries. |
| `the game data could not be generated` | Read the message above it. Check the ROM revision and the network. See [local data](local-data.md). |
| `another \`pokegent play\` already uses ...` | Stop the other run, or use another `--home` and `--port`. |
| `no Pokegent run answers on 127.0.0.1:19760` | Start `play`, and give both sides the same `--port`. A Windows client reaches a WSL run only if WSL forwards localhost. |
| `--model needs --base-url` | Give the endpoint URL. |
| `the player stopped: ...` | The endpoint failed or the model gave no valid option. The run saved; fix it and run `play` again. |
| `No decision is open. status: running` | An action is still running. Observe again. |
| `status: safe_pause` or `stopped` | The run is over. Read `stop_reason` in the newest `summary.json`, then run `play` again. |
| `REFUSED, nothing was pressed` | The frame was stale or the id was not offered. Decide again on the frame shown. Do not resend the same refused id; three identical ones count as a failure. |
| A screen with no fitting option | Take a screenshot and use the `key:*` options. |

For `pokegent run` without the `play` wrapper, see the [bridge reference](server.md) and
[configuration](configuration.md).
