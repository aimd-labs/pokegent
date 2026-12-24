"""``pokegent play``: one command from a ROM to a playing agent.

It owns one private home directory (``~/.pokegent``) and composes the existing commands:
``rom-data setup`` when the generated data is missing, then ``run --decider agent`` on the newest
save. With ``--model`` the built-in player answers; without it the bridge waits for any harness.
"""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import subprocess
import sys
import threading
import time
from pathlib import Path

from pokegent.agent.client import DEFAULT_PORT, Bridge, BridgeDown, BridgeError, has_frame
from pokegent.agent.games import FIRST_GAME, GameError, Games, default_home, sync
from pokegent.agent.model import ChatModel, ModelError
from pokegent.agent.player import Player
from pokegent.fsutil import lock_file
from pokegent.journal import save_name
from pokegent.removed import RemovedFlag

CHECKPOINT_EVERY = 50


class PlayError(RuntimeError):
    """A prerequisite is missing; the text says which one and what to do."""


def add_parser(sub: argparse._SubParsersAction) -> None:
    p = sub.add_parser(
        "play",
        help="Set up, resume and play in one command",
        description="Prepare the private game data once, resume the newest save (or start a new "
        "game when there is none) and play. With --model a model plays; without it, connect any "
        "agent with `pokegent mcp`.",
    )
    p.add_argument("--rom", help="your FireRed (USA, Rev 0) ROM; remembered after the first run")
    p.add_argument("--home", help="private data and save directory (default: ~/.pokegent)")
    start = p.add_mutually_exclusive_group()
    start.add_argument("--new-game", action="store_true",
                       help="start a new game; the others are kept")
    start.add_argument("--from", dest="start_from", metavar="SAVE",
                       help="go on from this save (`pokegent saves` lists them); <game>/<save> "
                       "takes one of another game")
    start.add_argument("--state", help="start from this savestate; it is only read")
    p.add_argument("--game", metavar="NAME",
                   help="which game to play (default: the last one); with --new-game or --from, "
                   "the name of the new one")
    p.add_argument("--model", help="let this model play")
    p.add_argument("--goal", default="", metavar="TEXT",
                   help="with --model: what to do in this run, in your own words")
    p.add_argument("--base-url", help="its endpoint, for example http://127.0.0.1:11434/v1")
    p.add_argument("--api-key-env", default="POKEGENT_API_KEY", metavar="NAME",
                   help="environment variable that holds the API key (default: %(default)s)")
    p.add_argument("--model-extra", metavar="JSON",
                   help='extra request fields, for example \'{"temperature": 0.3}\'')
    p.add_argument("--port", type=int, default=DEFAULT_PORT, help="agent bridge port")
    p.add_argument("--realtime", action="store_true",
                   help="play at the speed of the console, so that you can watch")
    p.add_argument("--dashboard-port", action=RemovedFlag)
    p.add_argument("--max-steps", type=int, default=1_000_000)


def resolve_rom(asked: str | None, games: Games) -> Path:
    raw = asked or os.environ.get("FIRERED_ROM_PATH") or games.remembered().get("rom")
    if not raw:
        raise PlayError("no ROM given: pokegent play --rom /path/to/your/firered.gba")
    rom = Path(raw).expanduser().resolve()
    if not rom.is_file():
        raise PlayError(f"ROM not found: {rom}")
    games.remember(rom=str(rom))
    return rom


def build_model(args: argparse.Namespace) -> ChatModel | None:
    if not args.model:
        if args.base_url or args.goal:
            raise PlayError(f"{'--base-url' if args.base_url else '--goal'} needs --model")
        return None
    if not args.base_url:
        raise PlayError("--model needs --base-url (game state is sent there, so no default)")
    try:
        extra = json.loads(args.model_extra) if args.model_extra else {}
        if not isinstance(extra, dict):
            raise ValueError("not an object")
    except ValueError as exc:
        raise PlayError(f"--model-extra must be a JSON object: {exc}") from None
    try:
        return ChatModel(args.model, args.base_url, os.environ.get(args.api_key_env, ""),
                         extra=extra)
    except ModelError as exc:
        raise PlayError(str(exc)) from None


def check_backend() -> None:
    try:
        import mgba.core  # noqa: F401
    except Exception as exc:
        hint = (
            "the emulator binding has no Windows build: run `pokegent play` inside WSL. "
            "`pokegent mcp` and `pokegent step` work from Windows against it."
            if os.name == "nt"
            else "install it as described in docs/getting-started/native-install.md"
        )
        raise PlayError(f"the mGBA backend does not load ({type(exc).__name__}: {exc}); {hint}")


def ensure_data(rom: Path, home: Path) -> None:
    """Point this process at the generated data, building it on the first run."""
    data = Path(os.environ.setdefault("POKEGENT_LOCAL_DATA_DIR", str(home / "data")))
    os.environ.setdefault("POKEGENT_ROM_DATA_CACHE", str(home / "cache"))
    if data.is_dir():
        return  # complete by construction (atomic rename); the runtime refills a missing cache
    print("First run: generating private game data from your ROM (needs network once) ...")
    done = subprocess.run(
        [sys.executable, "-m", "pokegent.cli", "rom-data", "setup",
         "--rom", str(rom), "--out-dir", str(data)], check=False,
    )
    if done.returncode:
        raise PlayError("the game data could not be generated; see the message above")


def settings(home: Path) -> Path:
    """The run's settings file. Written once with the agent defaults, then the user's own."""
    path = home / "pokegent.yaml"
    if not path.exists():
        path.write_text(
            "# Settings of `pokegent play` (docs/configuration.md).\n"
            "field:\n"
            "  open: true  # offer the whole map; the objective only marks options\n",
            encoding="utf-8",
        )
    return path


def choose_game(args: argparse.Namespace, games: Games) -> tuple[str, Path | None]:
    """Which game to play and the savestate it goes on from; ``None``: from the title screen."""
    asked = args.game
    if asked is not None:
        try:
            asked = save_name(asked)
        except ValueError as exc:
            raise PlayError(str(exc).replace("a save", "a game", 1)) from None
    known = games.names()
    if args.new_game:
        if asked in known:
            raise PlayError(f"the game {asked!r} exists already; choose another name")
        return asked or games.new_name(), None
    if args.start_from:
        # A name that is not there yet is a copy: the old game stays as it is.
        source = asked if asked in known else games.current()
        state = games.find_save(args.start_from, source)
        return asked or state.relative_to(games.root).parts[0], state
    if args.state:
        return asked or games.current() or games.new_name(), Path(args.state).expanduser().resolve()
    if not known:
        return asked or FIRST_GAME, None
    if asked is None and (asked := games.current()) is None:
        raise PlayError(f"which game? Say --game with one of: {', '.join(known)}")
    return games.must_exist(asked), games.newest(asked)


def run_arguments(args: argparse.Namespace, rom: Path, games: Games) -> tuple[list[str], Path]:
    """The ``run`` command and the folder of the game it plays."""
    game, state = choose_game(args, games)
    folder = games.folder(game)
    (folder / "runs").mkdir(parents=True, exist_ok=True)
    if args.start_from:
        games.set_aside(game)
    games.remember(game=game)
    out = folder / "runs" / time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    argv = ["run", "--rom", str(rom), "--decider", "agent", "--out", str(out),
            "--objective", str(folder / "objective.json"), "--on-objective-done", "continue",
            "--config", str(settings(games.home)), "--external-port", str(args.port),
            "--max-steps", str(args.max_steps),
            "--checkpoint-every", str(CHECKPOINT_EVERY)]
    argv += ["--state", str(state)] if state else ["--new-game"]
    if args.realtime:
        argv.append("--realtime")
    print(f"Game {game!r}: " + (f"resuming {state}" if state else "starting from the title screen"))
    return argv, folder


def start_player(
    model: ChatModel, port: int, folder: Path, goal: str = ""
) -> tuple[threading.Thread, list[str]]:
    """Play from a second thread; the emulator loop and its signal handling need the main one."""
    failure: list[str] = []
    bridge = Bridge(port)

    def body() -> None:
        try:
            player = Player(bridge, model, notes_file=folder / "notes.txt",
                            log=lambda line: print(line, flush=True), goal=goal)
            reason = player.play()
            if has_frame(bridge.frame(wait=0)):  # nobody is left to answer it
                raise PlayError(reason)
        except BridgeDown:
            pass  # the run is over
        except Exception as exc:
            failure.append(f"{type(exc).__name__}: {exc}")
            try:
                bridge.interrupt()  # an open decision waits forever; end the run and save
            except BridgeError:
                pass

    thread = threading.Thread(target=body, name="pokegent-player", daemon=True)
    thread.start()
    return thread, failure


def run(args: argparse.Namespace) -> int:
    from pokegent.cli import main

    home = default_home(args.home)
    games = Games(home)
    try:
        home.mkdir(parents=True, exist_ok=True)
        with (home / "play.lock").open("a+") as lock:
            try:
                lock_file(lock, blocking=False)
            except BlockingIOError:
                raise PlayError(f"another `pokegent play` already uses {home}") from None
            model = build_model(args)
            rom = resolve_rom(args.rom, games)
            check_backend()
            ensure_data(rom, home)
            argv, folder = run_arguments(args, rom, games)
            failure: list[str] = []
            if model is not None:
                _, failure = start_player(model, args.port, folder, args.goal)
            else:
                print(f"Waiting for your agent on port {args.port}: connect it with "
                      f"`pokegent mcp --port {args.port}`")
            try:
                main(argv)
                code = 0
            except SystemExit as exc:
                code = exc.code if isinstance(exc.code, int) else 1
            if failure:
                print(f"ERROR: the player stopped: {failure[0]}", file=sys.stderr)
                code = code or 1
            if (Path(argv[argv.index("--out") + 1]) / "final.state").is_file():
                print("Saved. `pokegent play` continues from here.")
            try:
                sync(home, print)
            except (OSError, ValueError, sqlite3.Error) as exc:  # `pokegent runs` tries again
                print(f"The run ledger was not updated: {exc}", file=sys.stderr)
            return code
    except (PlayError, GameError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
