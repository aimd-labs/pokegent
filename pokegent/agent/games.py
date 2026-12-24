"""Your games: named playthroughs with their saves, and what each run achieved.

``<home>/games/<name>/`` holds everything one playthrough owns: its runs with their savestates, the
objective and the notebook. ``<home>/ledger.sqlite3`` is filled from the runs and can be rebuilt.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import time
from collections.abc import Callable, Iterable
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from pokegent import journal

FIRST_GAME = "main"
STATES = ("final.state", "saves/*.state", "checkpoints/ckpt-*.state")
INGEST_LINES = 10_000


class GameError(RuntimeError):
    """There is no such game or save; the text names the ones there are."""


def default_home(asked: str | None = None) -> Path:
    return Path(asked or os.environ.get("POKEGENT_HOME") or "~/.pokegent").expanduser().resolve()


@dataclass(frozen=True)
class Save:
    path: Path
    run: Path

    @property
    def name(self) -> str:
        """The given name; a run's end is called by the run, a checkpoint by both."""
        if self.path.parent.name == "saves":
            return self.path.stem
        return (self.run.name if self.path.parent == self.run
                else f"{self.run.name}-{self.path.stem.removeprefix('ckpt-')}")

    @property
    def named(self) -> bool:
        return self.path.parent.name == "saves"

    @property
    def at(self) -> float:
        return self.path.stat().st_mtime_ns / 1e9

    def about(self) -> dict[str, Any]:
        """Badges, clock and place, from the journal line of this save or the last one before."""
        mine, best = self.path.relative_to(self.run).as_posix(), {}
        for _, row in journal.read(self.run):
            if row.get("save") == mine:
                best = row
            elif not best.get("save") and _seconds(row["at"]) <= self.at + 1:
                best = row
        return best


class Games:
    def __init__(self, home: Path) -> None:
        self.home = home
        self.root = home / "games"
        self.settings = home / "play.json"

    def remembered(self) -> dict[str, Any]:
        try:
            kept = json.loads(self.settings.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}  # a damaged convenience file only costs the shortcut
        return kept if isinstance(kept, dict) else {}

    def remember(self, **facts: str) -> None:
        self.settings.write_text(json.dumps({**self.remembered(), **facts}), encoding="utf-8")

    def names(self) -> list[str]:
        if not self.root.is_dir():
            return []
        return sorted(path.name for path in self.root.iterdir() if path.is_dir())

    def current(self) -> str | None:
        """The game played last."""
        name, names = self.remembered().get("game"), self.names()
        return name if name in names else names[0] if len(names) == 1 else None

    def folder(self, name: str) -> Path:
        return self.root / name

    def new_name(self) -> str:
        names = self.names()
        if not names:
            return FIRST_GAME
        return next(name for n in range(2, len(names) + 3)
                    if (name := f"game-{n}") not in names)

    def runs(self, name: str) -> list[Path]:
        folder = self.folder(name) / "runs"
        return sorted(path for path in folder.iterdir() if path.is_dir()) if folder.is_dir() else []

    def saves(self, name: str) -> list[Save]:
        """Every savestate of a game, newest first."""
        found = [Save(path, run) for run in self.runs(name)
                 for pattern in STATES for path in run.glob(pattern)]  # fmt: skip
        return sorted(found, key=lambda save: save.at, reverse=True)

    def newest(self, name: str) -> Path | None:
        return next((save.path for save in self.saves(name)), None)

    def must_exist(self, name: str) -> str:
        if name not in self.names():
            known = ", ".join(self.names()) or "none yet"
            raise GameError(f"there is no game {name!r} (games: {known}). To start it: "
                            f"pokegent play --new-game --game {name}")
        return name

    def find_save(self, words: str, game: str | None) -> Path:
        """``save`` of ``game``, or ``game/save`` of any."""
        owner, slash, name = words.rpartition("/")
        owner = self.must_exist(owner) if slash else game
        if owner is None:
            raise GameError(f"which game? Say --from <game>/{words}")
        saves = self.saves(owner)
        found = next((save.path for save in saves if save.name.lower() == name.lower()), None)
        if found is None:
            known = ", ".join(dict.fromkeys(save.name for save in saves if save.named)) or "none"
            raise GameError(f"game {owner!r} has no save {name!r} (named saves: {known}; "
                            f"all: pokegent saves --all)")
        return found

    def set_aside(self, name: str) -> None:
        """Going back in time leaves the later plan behind; the files stay, renamed."""
        stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
        for file in ("objective.json", "notes.txt"):
            if (path := self.folder(name) / file).is_file():
                path.rename(path.with_name(f"{file}.{stamp}.old"))

    def tidy(self) -> int:
        """Delete the automatic checkpoints of finished runs, but not of a game's newest one."""
        freed = 0
        for name in self.names():
            for run in self.runs(name)[:-1]:
                if (run / "final.state").is_file():
                    for path in run.glob(STATES[2]):
                        freed += path.stat().st_size
                        path.unlink()
        return freed


# -- the ledger ------------------------------------------------------------------------------------


def _facts(row: dict[str, Any], before: set[tuple]) -> tuple[dict[str, Any], set[tuple]]:
    """What a journal line adds to the lines before it, as a ledger observation."""
    from pokegent.ledger_observations import milestone_payload

    payload = milestone_payload(row)
    now = {tuple(fact) for fact in payload["milestones"]}
    return {**payload, "milestones": [list(fact) for fact in sorted(now - before)]}, before | now


def sync(home: Path, log: Callable[[str], None] = lambda _text: None) -> Path:
    """Bring the ledger up to date with every run, also those that were killed."""
    from pokegent.ledger import open_ledger
    from pokegent.ledger_ingest import ingest_run
    from pokegent.ledger_ingest_cli import MissingRunIdentity, _event_paths, _identity
    from pokegent.ledger_observations import ingest_observation

    games, path = Games(home), home / "ledger.sqlite3"
    with closing(open_ledger(path)) as db:
        done = {row[0] for row in db.execute("SELECT id FROM runs WHERE wall_seconds IS NOT NULL")}
        for game in games.names():
            for run in games.runs(game):
                segment = "segment:" + hashlib.sha256(str(run.resolve()).encode()).hexdigest()
                if segment in done:
                    continue
                try:
                    events = _event_paths(run)
                    run_id = _identity(events, run)
                    # All of a run or nothing: a finished one is never looked at again.
                    with db:
                        db.execute("INSERT OR IGNORE INTO saves(id,label,source_ref) "
                                   "VALUES(?,?,'play')", (game, game))  # fmt: skip
                        while ingest_run(
                            db, save_id=game, segment_id=segment, run_id=run_id,
                            event_paths=[*events, run / "events.jsonl"],
                            summary_path=run / "summary.json", max_lines=INGEST_LINES,
                        ) == INGEST_LINES:  # fmt: skip
                            pass
                        known: set[tuple] = set()
                        for number, row in journal.read(run):
                            if row.get("map") is None:
                                continue
                            facts, known = _facts(row, known)
                            ingest_observation(
                                db, save_id=game, segment_id=segment, observed_at=row["at"],
                                observation_id=f"journal:{number}", source_ref=journal.FILE,
                                payload=facts)  # fmt: skip
                except MissingRunIdentity:
                    continue  # it ended before the first event
                except ValueError as exc:
                    log(f"run {run.name} is not in the ledger: {exc}")
    return path


def _seconds(stamp: str) -> float:
    return datetime.fromisoformat(stamp.replace("Z", "+00:00")).timestamp()


def report(ledger: Path, game: str | None = None) -> list[dict[str, Any]]:
    """One row per run, oldest first."""
    from pokegent.ledger_queries import open_readonly

    with closing(open_readonly(ledger)) as db:
        rows = db.execute(
            "SELECT id,save_id,player,started_at,wall_seconds,decisions,failed,exit_reason,"
            "(SELECT max(observed_at) FROM ingested_events e WHERE e.segment_id=runs.id),"
            "(SELECT count(*) FROM battles b WHERE b.segment_id=runs.id AND result='won'),"
            "(SELECT count(*) FROM battles b WHERE b.segment_id=runs.id AND result='lost'),"
            "(SELECT min(observed_at) FROM observation_clocks c WHERE c.segment_id=runs.id) "
            "FROM runs WHERE ? IS NULL OR save_id=? ORDER BY started_at,id", (game, game),
        ).fetchall()
        badges: dict[str, dict[str, str]] = {}
        for run, badge, at in db.execute(
            "SELECT segment_id,value,min(wall_at) FROM milestones WHERE kind='badge' "
            "GROUP BY segment_id,value"):  # fmt: skip
            badges.setdefault(run, {})[badge] = at
    found = []
    for (run, save, player, started, wall, decisions, failed, reason, last, won, lost,
         first) in rows:  # fmt: skip
        mine = badges.get(run, {})
        begun = _seconds(started) if started else None
        if wall is None and begun and last:
            wall = _seconds(last) - begun  # killed: up to its last sign of life
        found.append({
            "game": save, "player": player, "started": started,
            "seconds": round(wall) if wall is not None else None,
            "decisions": decisions, "failed": failed, "won": won, "lost": lost,
            "badges": len(mine),
            "badges_won": {badge: round(_seconds(at) - begun) for badge, at in sorted(mine.items())
                           if begun and at != first},
            "ended": reason,
        })  # fmt: skip
    return found


def by_player(rows: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """The runs of each model or harness added up."""
    totals: dict[str, dict[str, Any]] = {}
    for row in rows:
        total = totals.setdefault(row["player"] or "?", {
            "runs": 0, "seconds": 0, "decisions": 0, "failed": 0, "won": 0, "lost": 0,
            "badges_won": 0})  # fmt: skip
        total["runs"] += 1
        total["badges_won"] += len(row["badges_won"])
        for key in ("seconds", "decisions", "failed", "won", "lost"):
            total[key] += row[key] or 0
    return [{"player": player, **total} for player, total in sorted(totals.items())]


# -- commands --------------------------------------------------------------------------------------


def _clock(seconds: float | None) -> str:
    if seconds is None:
        return "?"
    minutes, rest = divmod(round(seconds), 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours}:{minutes:02}:{rest:02}"


def _when(seconds: float | None) -> str:
    """In the clock of the person who reads it."""
    return "?" if seconds is None else time.strftime("%Y-%m-%d %H:%M", time.localtime(seconds))


def _place(row: dict[str, Any]) -> str:
    from pokegent.games.gen3.firered.maps.map_names import map_label, map_name

    try:
        group, number = map(int, row["map"].split(":"))
        return map_label(map_name(group, number) or row["map"])
    except (KeyError, ValueError, AttributeError):
        return ""
    except RuntimeError:  # the map names come from the ROM and are not there yet
        return f"map {row['map']}"


def _describe(about: dict[str, Any]) -> str:
    count = len(about.get("badges") or ())
    clock = about.get("game_seconds")
    facts = [_place(about), f"{count} badge{'' if count == 1 else 's'}" if about.get("map") else "",
             f"clock {_clock(clock)}" if clock is not None else ""]  # fmt: skip
    return ", ".join(filter(None, facts))


def _table(rows: list[tuple]) -> str:
    texts = [[str(cell) for cell in row] for row in rows]
    widths = [max(map(len, column)) for column in zip(*texts, strict=True)]
    return "\n".join("  ".join(cell.ljust(width) for cell, width in zip(row, widths, strict=True))
                     .rstrip() for row in texts)


def add_parsers(sub: argparse._SubParsersAction) -> None:
    saves = sub.add_parser("saves", help="List your games and their saves")
    saves.add_argument("--all", action="store_true", help="also list automatic saves")
    saves.add_argument("--tidy", action="store_true",
                       help="delete automatic checkpoints of finished runs; named saves, the end "
                       "of every run and each game's newest run stay")
    runs = sub.add_parser("runs", help="Who played how well: every run and a sum per model")
    for parser in (saves, runs):
        parser.add_argument("--game", help="only this game")
        parser.add_argument("--home", help="private data and save directory (default: ~/.pokegent)")
        parser.add_argument("--json", action="store_true", help="emit JSON")


def run_saves(args: argparse.Namespace) -> int:
    games = Games(default_home(args.home))
    os.environ.setdefault("POKEGENT_LOCAL_DATA_DIR", str(games.home / "data"))
    try:
        names = [games.must_exist(args.game)] if args.game else games.names()
    except GameError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    if args.tidy:
        print(f"Freed {games.tidy() / 1e6:.1f} MB.")
        return 0
    listed = {name: [save for n, save in enumerate(games.saves(name))
                     if n == 0 or save.named or args.all] for name in names}  # fmt: skip
    if args.json:
        print(json.dumps({name: [{"save": save.name, "named": save.named, "path": str(save.path),
                                  "at": round(save.at), **save.about()} for save in saves]
                          for name, saves in listed.items()}, ensure_ascii=False))  # fmt: skip
        return 0
    if not names:
        print("No games yet. Start one: pokegent play --rom /path/to/firered.gba")
    for name, saves in listed.items():
        print(name + (" (played last)" if name == games.current() and len(names) > 1 else ""))
        rows = [("", save.name if save.named or args.all else "newest",
                 _when(save.at), _describe(save.about()))
                for save in saves]  # fmt: skip
        print(_table(rows) if rows else "  no saves yet")
    if any(save.named for saves in listed.values() for save in saves):
        print("\nStart from one: pokegent play --from <save>  (a copy: add --game <new name>)")
    return 0


def run_runs(args: argparse.Namespace) -> int:
    import sqlite3

    home = default_home(args.home)
    try:
        if args.game:
            Games(home).must_exist(args.game)
        elif not Games(home).names():
            raise GameError("no games yet; start one with: pokegent play")
        rows = report(sync(home, lambda text: print(text, file=sys.stderr)), args.game)
    except (GameError, OSError, ValueError, sqlite3.Error) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps({"runs": rows, "players": by_player(rows)}, ensure_ascii=False))
        return 0
    print(_table([("started", "game", "player", "time", "decisions", "failed", "fights won",
                   "lost", "badges", "new badges after")] + [
        (_when(_seconds(row["started"]) if row["started"] else None), row["game"],
         row["player"] or "?",
         _clock(row["seconds"]), row["decisions"], row["failed"], row["won"], row["lost"],
         row["badges"], ", ".join(f"badge {badge} {_clock(after)}"
                                  for badge, after in row["badges_won"].items()))
        for row in rows]))  # fmt: skip
    totals = by_player(rows)
    if len(totals) > 1:
        print("\n" + _table([("player", "runs", "time", "decisions", "failed", "fights won",
                              "lost", "new badges")] + [
            (row["player"], row["runs"], _clock(row["seconds"]), row["decisions"], row["failed"],
             row["won"], row["lost"], row["badges_won"]) for row in totals]))  # fmt: skip
    return 0
