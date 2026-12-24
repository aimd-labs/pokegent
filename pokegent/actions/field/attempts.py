"""Attempt ledger: retain bounded outcome history as an explicit option hint.

Key: ``(target id, map, capability signature)``. A failed attempt counts; three failures without
progress is reported on the still-selectable option;
a change of the key makes it available again by itself: a new map is a new key, and the capability
signature changes with badges, party species, field moves among the party's moves, and any event
flag. That is the "after a flag/team/move/map change allow it again" rule without a lifetime ban.

A typed failure that still made durable progress (the executor observed a real field-state change)
does not count and clears the counter. Generator-local movement (a macro walked a few steps before
being dropped) is not durable progress; its cleanup row is staged against the exact attempt identity
(``DecisionFrame.decision_id``) and finalized by the runner's terminal outcome. The ledger is
deterministic (no clock), bounded, and serialisable (``to_dict`` / ``from_dict``) so a supervisor
can persist it across restarts.
"""

from __future__ import annotations

import hashlib
from collections import Counter, deque
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from pokegent.errors import ErrorCode
from pokegent.games.gen3.firered.maps.obstacles import ROLES
from pokegent.games.gen3.firered.reader.schemas import StateSnapshot
from pokegent.options.models import Option
from pokegent.options.registry import option_target_key

#: gen-3 move ids of the field moves (include/constants/moves.h); used only to detect a change of
#: what the party can do on the map
FIELD_MOVES = {
    15: "cut",
    19: "fly",
    57: "surf",
    70: "strength",
    127: "waterfall",
    148: "flash",
    249: "rock_smash",
    291: "dive",
}

LedgerKey = tuple[str, int, int, str]
SignReadKey = tuple[str, int, int, str | None]
FieldMoveDeclineKey = tuple[str, int, int, str | None]
PendingObstacle = tuple[str, int, int, int, int | None]
TypedActionKey = tuple[str, str, tuple[int, int], tuple[int, int, int] | None, tuple[int, ...]]
CleanupKey = tuple[LedgerKey, str]
TYPED_FAILURE_LIMIT = 2


def capability_signature(snapshot: StateSnapshot) -> str:
    """A short digest that changes when the player's options change (badge, team, move, flag)."""
    badges = snapshot.player.badges if snapshot.player else ()
    species = sorted(m.species for m in snapshot.party)
    moves = sorted(
        {
            FIELD_MOVES[mv.move_id]
            for m in snapshot.party
            for mv in m.moves
            if mv.move_id in FIELD_MOVES
        }
    )
    flags = snapshot.flags.set_ids if snapshot.flags else ()
    h = hashlib.sha1(usedforsecurity=False)
    h.update(repr((tuple(badges), species, moves)).encode("ascii"))
    h.update(bytes(len(flags).to_bytes(4, "little")))
    h.update(b",".join(str(f).encode("ascii") for f in flags))
    return h.hexdigest()[:16]


def field_failure_scope(
    snapshot: StateSnapshot, goal_id: str | None, goal_revision: int | None
) -> tuple | None:
    """Map evidence shared by field actions; walking alone leaves this scope intact."""
    state = snapshot.map
    if state is None or state.player is None:
        return None
    p = state.player
    return (
        (goal_id, goal_revision),
        (state.identity.group, state.identity.number, state.identity.layout_id),
        (p.elevation, p.surfing, p.biking, p.underwater),
        (state.strength_active, state.flash_level),
        state.grid.blocks,
        tuple(sorted(
            (obj.local_id, obj.x, obj.y, obj.elevation, obj.blocks_navigation)
            for obj in state.objects
            if obj.role in ROLES
        )),
        tuple((event.index, event.active) for event in state.coord_events),
        capability_signature(snapshot),
    )


def _approach_scope(
    snapshot: StateSnapshot, goal_id: str | None, goal_revision: int | None
) -> tuple:
    """Only the evidence a battle must not disturb: map, player tile, Strength and boulders."""
    state = snapshot.map
    assert state is not None and state.player is not None
    p = state.player
    return (
        (goal_id, goal_revision),
        (state.identity.group, state.identity.number, state.identity.layout_id),
        (p.avatar_x, p.avatar_y, p.elevation, p.surfing, p.biking, p.underwater),
        state.strength_active,
        tuple(sorted(
            (
                obj.local_id, obj.x, obj.y, obj.elevation,
                obj.hidden_flag_set, obj.blocks_navigation,
            )
            for obj in state.objects
            if obj.role == "boulder"
        )),
        state.grid.blocks,
    )


def _approach_change_reason(
    pending: InterruptedApproach,
    snapshot: StateSnapshot,
    goal_id: str | None,
    goal_revision: int | None,
) -> str | None:
    state = snapshot.map
    if state is None or state.player is None:
        return "map_unreadable"
    now = _approach_scope(snapshot, goal_id, goal_revision)
    old = pending.scope
    if now[0] != old[0]:
        return "objective_changed"
    if now[1] != old[1] or now[5] != old[5]:
        return "map_changed"
    if now[2] != old[2]:
        return "player_moved"
    if now[3] != old[3]:
        return "strength_changed"
    if now[4] != old[4]:
        return "boulders_moved"
    p = state.player
    if (p.avatar_x, p.avatar_y) != pending.player:
        return "player_moved"
    return None


def typed_action_key(snapshot: StateSnapshot, option: Option) -> TypedActionKey:
    """Distinguish a changed target or approach from a shorter walk to the same stand tile."""
    state = snapshot.map
    assert state is not None and state.player is not None
    target = option.facts.get("target", {})
    local_id = target.get("local_id") if isinstance(target, Mapping) else None
    obj = state.object_by_local_id(local_id) if local_id is not None else None
    p = state.player
    approach = tuple(option.facts.get("approach_tile", (p.avatar_x, p.avatar_y)))
    requirement = option.facts.get("requirement", {})
    item_id = option.executor_args.get("item_id")
    if isinstance(requirement, Mapping):
        item_id = requirement.get("item_id", item_id)
    quantities = tuple(
        item.quantity for pocket in snapshot.bag for item in pocket.items if item.item_id == item_id
    ) if item_id is not None else ()
    return (
        option.id, option_target_key(option), approach,
        (obj.x, obj.y, obj.elevation) if obj is not None else None,
        quantities,
    )


@dataclass
class Attempt:
    failures: int = 0
    last_reason: str = ""
    total: int = 0


@dataclass(frozen=True)
class PendingCleanup:
    """A macro generator's cleanup row, staged for one concrete attempt.

    The macro's generator-local movement is deliberately not retained: it is not durable progress
    and must never reset the failure counter.  Finalization uses the runner's typed outcome instead
    (Refs #653/#654).
    """

    reason: str


@dataclass(frozen=True)
class InterruptedApproach:
    """The objective warp that a battle cut off, scoped to the state it was offered in.

    A battle handoff is not failure evidence.  If the player and the boulders are still where
    the game put them when control returned to the field, the same warp can be offered again
    without weakening the bounded failure ledger.  Any changed evidence turns the retry into an
    explicit reason instead (Refs #653/#654).
    """

    option_id: str
    goal_id: str | None
    goal_revision: int | None
    scope: tuple
    player: tuple[int, int]


def passing_flags(flags: Any) -> frozenset[int]:
    """The flags a map forgets when it is left: how far a puzzle on it is solved."""
    return frozenset(flag for flag in getattr(flags, "set_ids", ()) if flag < 0x20)


@dataclass
class AttemptLedger:
    limit: int = 3
    max_entries: int = 512
    entries: dict[LedgerKey, Attempt] = field(default_factory=dict)
    #: Successfully read signs, scoped to the objective and map.
    sign_reads: set[SignReadKey] = field(default_factory=set)
    #: (option, map group, map number) of what was looked at -> when, counted up
    #: when a sign or thing was last looked at, counted up, and the map's passing flags then
    looked_at: dict[tuple[str, int, int], tuple[int, frozenset[int]]] = field(default_factory=dict)
    #: Field moves declined at a prompt, scoped to the objective and map.
    field_move_declines: set[FieldMoveDeclineKey] = field(default_factory=set)
    #: Scripted blockers whose battle has started but whose durable field state must be checked
    #: after battle cleanup returns control to ``field.free``.
    pending_obstacles: set[PendingObstacle] = field(default_factory=set)
    #: Recent field-action outcomes in the current durable scope. None advances the window.
    _field_scope: tuple | None = field(default=None, init=False)
    _typed_failures: deque[tuple[TypedActionKey, ErrorCode] | None] = field(
        default_factory=deque, init=False,
    )
    #: Generator cleanup rows keyed by the actual attempt (ledger key, decision id).  They are
    #: transient: a terminal result always finalizes or discards its own row, and the rows are not
    #: durable failure evidence until then, so they are not serialized.
    _cleanup_rows: dict[CleanupKey, PendingCleanup] = field(default_factory=dict, init=False)
    #: Transient retry permission for a battle-interrupted objective warp; not durable evidence.
    _interrupted_approach: InterruptedApproach | None = field(default=None, init=False)

    def __post_init__(self) -> None:
        if self.limit < 1:
            raise ValueError("limit must be >= 1")

    @staticmethod
    def key(target_id: str, map_key: tuple[int, int], signature: str) -> LedgerKey:
        return (target_id, map_key[0], map_key[1], signature)

    def record_failure(
        self, key: LedgerKey, reason: str, *, progressed: bool = False, cleanup: bool = False,
        attempt: str = "",
    ) -> int:
        """Count a failed attempt; returns the failures now counted for the key.

        ``cleanup`` stages the bounded row written by a macro generator on its own exit.  It is
        keyed by ``attempt`` (the frame's decision id), never by the shared ledger key alone, so a
        later attempt cannot mistake it for its own.  Staging does not mutate the shared entry: the
        row is not durable failure evidence until ``finalize_cleanup`` applies the runner's typed
        terminal outcome.  In particular, generator-local ``progressed`` movement neither counts
        nor clears genuine earlier failures.
        """
        if cleanup:
            self._cleanup_rows[(key, attempt)] = PendingCleanup(reason)
            while len(self._cleanup_rows) > self.max_entries:
                self._cleanup_rows.pop(next(iter(self._cleanup_rows)))
            return self.failures(key)
        entry = self.entries.pop(key, None) or Attempt()
        entry.total += 1
        entry.last_reason = reason
        entry.failures = 0 if progressed else entry.failures + 1
        self.entries[key] = entry  # most recently touched last
        while len(self.entries) > self.max_entries:
            self.entries.pop(next(iter(self.entries)))
        return entry.failures

    def finalize_cleanup(
        self, key: LedgerKey, attempt: str, *, interrupted: bool = False, clear: bool = False
    ) -> bool:
        """Finalize this attempt's staged cleanup row from its typed terminal outcome.

        Returns True when a row for exactly ``attempt`` was finalized.  An interruption (or a typed
        success/durable-progress outcome, ``clear``) discards only this attempt's row without
        touching the shared entry, so genuine earlier failures, their reason and ``total`` survive.
        Any other terminal outcome (including a timeout whose macro made only generator-local
        movement) commits the cleanup as its own counted failure.  A newer attempt whose macro wrote
        no row is a no-op and can never retire an older attempt's row.
        """
        pending = self._cleanup_rows.pop((key, attempt), None)
        if pending is None:
            return False
        if interrupted or clear:
            return True
        self.record_failure(key, pending.reason)
        return True

    def note_interrupted_approach(
        self,
        option_id: str,
        snapshot: StateSnapshot,
        goal_id: str | None,
        goal_revision: int | None,
    ) -> None:
        """Remember a battle-cut objective warp at the field state control returned in."""
        state = snapshot.map
        if state is None or state.player is None:
            return
        p = state.player
        self._interrupted_approach = InterruptedApproach(
            option_id=option_id,
            goal_id=goal_id,
            goal_revision=goal_revision,
            scope=_approach_scope(snapshot, goal_id, goal_revision),
            player=(p.avatar_x, p.avatar_y),
        )

    def take_interrupted_approach(
        self, snapshot: StateSnapshot, goal_id: str | None, goal_revision: int | None
    ) -> tuple[str, str | None] | None:
        """``(option id, None)`` while the state is unchanged, else ``(option id, reason)``.

        A changed player tile, boulder, map or objective consumes the permission and exposes why
        the warp is not being re-offered; an unchanged state keeps it for the next decision.
        """
        pending = self._interrupted_approach
        if pending is None:
            return None
        reason = _approach_change_reason(pending, snapshot, goal_id, goal_revision)
        if reason is None:
            return pending.option_id, None
        self._interrupted_approach = None
        return pending.option_id, reason

    def clear_interrupted_approach(self, option_id: str | None = None) -> None:
        pending = self._interrupted_approach
        if pending is not None and (option_id is None or pending.option_id == option_id):
            self._interrupted_approach = None

    def record_success(self, key: LedgerKey) -> None:
        self.entries.pop(key, None)

    def observe_field_scope(self, scope: tuple) -> None:
        if scope != self._field_scope:
            self._field_scope = scope
            self._typed_failures.clear()

    def record_typed_outcome(
        self, scope: tuple, key: TypedActionKey, code: ErrorCode | None, *,
        clear: bool, window: int,
    ) -> None:
        if scope != self._field_scope:
            return
        if clear:
            self._typed_failures = deque(
                None if entry is not None and entry[0] == key else entry
                for entry in self._typed_failures
            )
        self._typed_failures.append((key, code) if code is not None else None)
        while len(self._typed_failures) > min(self.max_entries, window):
            self._typed_failures.popleft()

    def repeated_failure(self, key: TypedActionKey) -> ErrorCode | None:
        counts = Counter(
            entry[1] for entry in self._typed_failures if entry is not None and entry[0] == key
        )
        return next((code for code, count in counts.items() if count >= TYPED_FAILURE_LIMIT), None)

    def record_sign_read(
        self, option_id: str, map_key: tuple[int, int], goal_id: str | None,
        flags: Any = None,
    ) -> None:
        self.sign_reads.add((option_id, map_key[0], map_key[1], goal_id))
        last = max((when for when, _ in self.looked_at.values()), default=0)
        self.looked_at[(option_id, *map_key)] = last + 1, passing_flags(flags)

    def sign_was_read(self, option_id: str, map_key: tuple[int, int], goal_id: str | None) -> bool:
        return (option_id, map_key[0], map_key[1], goal_id) in self.sign_reads

    def record_field_move_decline(
        self, option_id: str, map_key: tuple[int, int], goal_id: str | None
    ) -> None:
        self.field_move_declines.add((option_id, map_key[0], map_key[1], goal_id))

    def field_move_was_declined(
        self, option_id: str, map_key: tuple[int, int], goal_id: str | None
    ) -> bool:
        return (option_id, map_key[0], map_key[1], goal_id) in self.field_move_declines

    def defer_obstacle_check(
        self,
        option_id: str,
        map_key: tuple[int, int],
        local_id: int,
        hide_flag: int | None,
    ) -> None:
        self.pending_obstacles.add((option_id, map_key[0], map_key[1], local_id, hide_flag))

    def settle_obstacle_checks(self, snapshot: StateSnapshot) -> None:
        """Confirm deferred blockers only after the battle/script returned to the field."""
        state = snapshot.map
        if state is None:
            return
        here = (state.identity.group, state.identity.number)
        for pending in tuple(self.pending_obstacles):
            _option_id, group, number, local_id, hide_flag = pending
            if here != (group, number):
                continue
            flag_set = bool(
                hide_flag is not None
                and snapshot.flags is not None
                and snapshot.flags.is_set(hide_flag)
            )
            obj = state.object_by_local_id(local_id)
            removed = obj is None or obj.hidden_flag_set is True or not obj.blocks_tile
            if flag_set or removed:
                self.pending_obstacles.discard(pending)

    def failures(self, key: LedgerKey) -> int:
        entry = self.entries.get(key)
        return entry.failures if entry else 0

    def hidden(self, key: LedgerKey) -> bool:
        return self.failures(key) >= self.limit

    def reason(self, key: LedgerKey) -> str:
        entry = self.entries.get(key)
        return entry.last_reason if entry else ""

    def reset(self) -> None:
        self.entries.clear()
        self.field_move_declines.clear()
        self.pending_obstacles.clear()
        self._typed_failures.clear()
        self._cleanup_rows.clear()
        self._interrupted_approach = None

    # -- persistence --------------------------------------------------------------------------
    def to_dict(self) -> dict:
        return {
            "limit": self.limit,
            "entries": [
                {"key": list(k), "failures": a.failures, "reason": a.last_reason, "total": a.total}
                for k, a in self.entries.items()
            ],
            "sign_reads": [list(k) for k in sorted(self.sign_reads, key=repr)],
            "field_move_declines": [list(k) for k in sorted(self.field_move_declines, key=repr)],
            "pending_obstacles": [list(k) for k in sorted(self.pending_obstacles, key=repr)],
        }

    @classmethod
    def from_dict(cls, data: dict) -> AttemptLedger:
        ledger = cls(limit=int(data.get("limit", 3)))
        for item in data.get("entries", []):
            t, g, n, sig = item["key"]
            ledger.entries[(str(t), int(g), int(n), str(sig))] = Attempt(
                int(item["failures"]), str(item.get("reason", "")), int(item.get("total", 0))
            )
        for item in data.get("sign_reads", []):
            if len(item) == 4:
                sign, group, number, goal = item
                ledger.sign_reads.add(
                    (str(sign), int(group), int(number), None if goal is None else str(goal))
                )
        for item in data.get("field_move_declines", []):
            if len(item) == 4:
                option, group, number, goal = item
                ledger.field_move_declines.add(
                    (str(option), int(group), int(number), None if goal is None else str(goal))
                )
        for item in data.get("pending_obstacles", []):
            if len(item) == 5:
                option, group, number, local_id, hide_flag = item
                ledger.pending_obstacles.add(
                    (
                        str(option),
                        int(group),
                        int(number),
                        int(local_id),
                        None if hide_flag is None else int(hide_flag),
                    )
                )
        return ledger
