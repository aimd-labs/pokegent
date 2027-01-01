"""Scene-agnostic progress measurement.

The monitor detects lack of semantic progress.  It never chooses or mutates game state; the
runner reports the observation and stops so the supervising agent can decide what happens next.
"""

from __future__ import annotations

import hashlib
import json
from collections import Counter, deque
from collections.abc import Iterable, Mapping
from typing import Any

INEFFECTIVE_OPTION_LIMIT = 3


def ineffective_eligible(scene_id: str | None) -> bool:
    """Field frames only: dialogs, menus and battles advance without a world change."""
    return bool(scene_id) and scene_id.startswith("field.")


#: Executors whose applied result legitimately leaves the semantic signature unchanged because the
#: outcome is a random roll: a fishing cast with no bite (Route 13 Super Rod Psyduck hunt, 1 Jan
#: 18:31Z) reported "did nothing" three times in a row.  Those are chance tries, not a dead offer.
INEFFECTIVE_IGNORED_EXECUTORS = frozenset({"field.fish"})


def ineffective_option_eligible(option: Any) -> bool:
    """Whether an applied option may count towards the "did nothing" advisory."""
    return getattr(option, "executor_ref", None) not in INEFFECTIVE_IGNORED_EXECUTORS


class ProgressMonitor:
    """Measure semantic progress across action-bearing field decisions.

    Two independent signals surface a stall:

    * ``decision_limit``  — ``decision_limit`` consecutive decisions with no
      semantic state change (position / party / bag / flags all unchanged).
    * ``option_loop``     — a closed CLIENT-side loop: over the FULL claimed
      repetition interval only ``<= loop_distinct_limit`` distinct option ids
      recur, AND the semantic signature RETURNS to an earlier value (a backdrop
      e.g. a warp ping ``warp:a:* <-> warp:b:*`` that hops between two cells
      forever).  This catches loops that *change position* on every step, which
      by design never trip ``decision_limit``, while a monotone grind that
      changes party state each step while reusing one option stays clean.
    * ``alternating_without_progress`` — a verified 2..4 warp/edge hop block
      repeated twice with the signature returning; a single trip, an unverified
      hop, a durable change or an unreadable map never arms it.

    The opt-in ``exit_cycle_guard`` independently recognises a three-action,
    two-map round trip the two-option detector cannot express.  It is default
    off and changes no legacy window or signature behavior.
    """

    def __init__(
        self,
        decision_limit: int,
        *,
        now: float,
        loop_window: int = 64,
        loop_distinct_limit: int = 2,
        loop_signature_limit: int = 4,
        loop_min_cycles: int = 3,
        exit_cycle_guard: bool = False,
        menu_decision_limit: int = 16,
    ) -> None:
        for name, value in (
            ("decision_limit", decision_limit),
            ("menu_decision_limit", menu_decision_limit),
            ("loop_window", loop_window),
            ("loop_distinct_limit", loop_distinct_limit),
            ("loop_signature_limit", loop_signature_limit),
            ("loop_min_cycles", loop_min_cycles),
        ):
            if isinstance(value, bool) or not isinstance(value, int) or value < 1:
                raise ValueError(f"{name} must be an integer >= 1")
        self.decision_limit = decision_limit
        #: Field-menu decisions (open the menu, walk to a row, cancel ...) are bounded
        #: separately: a single party-menu errand spends several decisions before it can
        #: change the state (live-1170 05:31:23Z: open_start, start:pokemon, party:<pid>,
        #: party_action:item, give, cancel x3 -> decision_limit:8 before it could recover,
        #: issue #1003).  They still are bounded, just not by the field budget.
        self.menu_decision_limit = menu_decision_limit
        self.last_progress_at = now
        self.last_progress_iteration = 0
        self.decisions_since_progress = 0
        self.menu_decisions_since_progress = 0
        self._signature: str | None = None
        self._verified_before: str | None = None
        self.loop_window = loop_window
        self.loop_distinct_limit = loop_distinct_limit
        self.loop_signature_limit = loop_signature_limit
        self.loop_min_cycles = loop_min_cycles
        self._capacity = loop_window * loop_min_cycles
        # Bounded (option_id, signature, exact map) triples covering the FULL claimed interval.
        self._window: list[tuple[str, str, tuple[int, int] | None]] = []
        if not isinstance(exit_cycle_guard, bool):
            raise ValueError("exit_cycle_guard must be a bool")
        self.exit_cycle_guard = exit_cycle_guard
        #: #133: exactly three identical three-entry blocks, never a longer history.
        self._cycle_window: deque[tuple[str, str, tuple[int, int]]] = deque(maxlen=9)
        self._cycle_map_key: tuple[int, int] | None = None
        #: #133: RAM-verified warp/edge hops in order, two copies of a 4-hop block.
        self._hop_window: deque[tuple[str, str, tuple[int, int] | None]] = deque(maxlen=8)
        self._hop_map_key: tuple[int, int] | None = None
        self._repeat_window: deque[str] = deque(maxlen=24)
        self._repeat_key: Any = None
        self._option_signature: str | None = None
        self._applied_option: tuple[str, str] | None = None
        self._ineffective_counts: Counter[str] = Counter()
        self._ineffective_reported: set[str] = set()

    def note_applied_option(self, option_id: str, signature: str) -> None:
        """Compare an applied option's starting state with the next observation."""
        self._applied_option = (option_id, signature)

    def ineffective_options(
        self, signature: str | None,
    ) -> tuple[dict[str, int], dict[str, int]]:
        """Current advisory counts and first threshold crossings in this run."""
        if signature is None or signature != self._option_signature:
            self._ineffective_counts.clear()
            self._option_signature = signature
        pending = self._applied_option
        self._applied_option = None
        if pending is not None and signature is not None and pending[1] == signature:
            self._ineffective_counts[pending[0]] += 1
        counts = {oid: count for oid, count in self._ineffective_counts.items()
                  if count >= INEFFECTIVE_OPTION_LIMIT}
        fresh = {oid: count for oid, count in counts.items()
                 if oid not in self._ineffective_reported}
        self._ineffective_reported.update(fresh)
        return counts, fresh

    def repeat_fact(self, snapshot: Any, goal_key: Any) -> dict[str, Any] | None:
        """Advisory repetition evidence; movement and UI changes do not retire it."""
        key = (semantic_progress_signature(snapshot, durable_only=True), goal_key)
        if key != self._repeat_key:
            self._repeat_window.clear()
            self._repeat_key = key
        counts = Counter(self._repeat_window)
        if max(counts.values(), default=0) < 4:
            return None
        return {
            "decisions": len(self._repeat_window),
            "options": dict(sorted(((oid, n) for oid, n in counts.items() if n >= 3),
                                   key=lambda pair: (-pair[1], pair[0]))[:3]),
            "hint": "same choices without party, bag or flag change; try a different "
                    "goal-directed option or look at your objective",
        }

    @staticmethod
    def _usable_map_key(value: Any) -> tuple[int, int] | None:
        if not isinstance(value, tuple) or len(value) != 2:
            return None
        group, number = value
        if type(group) is not int or type(number) is not int:
            return None
        return (group, number)

    def observe(
        self,
        signature: str,
        *,
        now: float,
        iteration: int,
        map_key: tuple[int, int] | None = None,
    ) -> bool:
        """Return true only for a verified action followed by a semantic state change."""
        usable_map = self._usable_map_key(map_key)
        if usable_map is None:
            self._cycle_window.clear()
            self._hop_window.clear()
        if self.exit_cycle_guard:
            self._cycle_map_key = usable_map
        self._hop_map_key = usable_map
        if self._signature is None:
            self._signature = signature
            self.last_progress_at = now
            self.last_progress_iteration = iteration
            return False
        progressed = self._verified_before is not None and signature != self._verified_before
        self._signature = signature
        self._verified_before = None
        if progressed:
            self.reset_window(now=now, iteration=iteration)
        return progressed

    def note_decision(
        self,
        *,
        verified: bool,
        option_id: str | None = None,
        cycle_verified: bool = False,
        repeat_eligible: bool = False,
        menu: bool = False,
    ) -> None:
        if repeat_eligible and option_id:
            self._repeat_window.append(option_id)
        if menu:
            self.menu_decisions_since_progress += 1
        else:
            self.decisions_since_progress += 1
        self._verified_before = self._signature if verified else None
        if verified and option_id and self._signature is not None:
            self._window.append((option_id, self._signature, self._hop_map_key))
            if len(self._window) > self._capacity:
                del self._window[0]
        if self.exit_cycle_guard:
            eligible = (
                cycle_verified is True
                and isinstance(option_id, str)
                and bool(option_id)
                and self._signature is not None
                and self._cycle_map_key is not None
            )
            if eligible:
                self._cycle_window.append(
                    (option_id, self._signature, self._cycle_map_key)
                )
            else:
                # Interrupted/failed/unverified/noneligible actions are not cycle evidence.
                self._cycle_window.clear()
        if (cycle_verified is True and isinstance(option_id, str)
                and option_id.startswith(("warp:", "edge:"))
                and self._signature is not None
                and self._hop_map_key is not None):
            self._hop_window.append((option_id, self._signature, self._hop_map_key))
        else:
            self._hop_window.clear()

    def alternating_reason(self) -> str | None:
        """Fire when a verified 2..4 warp/edge hop block repeats twice (closed)."""
        window = list(self._hop_window)
        if len(window) % 2 or not 4 <= len(window) <= 8:
            return None
        half = len(window) // 2
        first, second = window[:half], window[half:]
        if (first != second or self._signature != first[0][1]
                or len({sig for _, sig, _ in window}) < 2):
            return None
        options = "/".join(sorted({oid for oid, _, _ in first}))
        return f"alternating_without_progress:hops={half},options={options}"

    def due_reason(self) -> str | None:
        if self.decisions_since_progress >= self.decision_limit:
            return f"decision_limit:{self.decisions_since_progress}"
        if self.menu_decisions_since_progress >= self.menu_decision_limit:
            return f"menu_decision_limit:{self.menu_decisions_since_progress}"
        return self.loop_reason() or self.alternating_reason() or self.exit_cycle_reason()

    def exit_cycle_reason(self) -> str | None:
        """``exit_cycle`` only for three identical three-action blocks over two maps.

        Each entry is ``(option_id, full semantic signature, exact map identity)``.
        Equality of all three blocks is the closed-return proof: a new frontier,
        changed party/bag/flags or a same-map pattern breaks it.  A repeated action
        id alone is insufficient (three distinct ids, two exit ids and one
        ``strength:`` id are required).
        """
        if not self.exit_cycle_guard or len(self._cycle_window) != 9:
            return None
        entries = list(self._cycle_window)
        first, second, third = entries[0:3], entries[3:6], entries[6:9]
        if not first == second == third:
            return None
        if (
            self._signature != first[0][1]
            or self._cycle_map_key != first[0][2]
        ):
            # The post-action observation must prove the return to the block start.
            return None
        if first[0][2] == first[1][2] or first[1][2] != first[2][2]:
            # Real two-floor shape: warp A -> strength on B -> warp B back to A.
            return None
        options = [entry[0] for entry in first]
        maps = {entry[2] for entry in entries}
        exits = [oid for oid in options if oid.startswith(("warp:", "edge:"))]
        if (
            len(set(options)) != 3
            or len(maps) != 2
            or len(exits) != 2
            or not first[0][0].startswith(("warp:", "edge:"))
            or not first[1][0].startswith("strength:")
            or not first[2][0].startswith(("warp:", "edge:"))
        ):
            return None
        return "exit_cycle:entries=9,actions=3,maps=2"

    def _loop_band(self) -> list[tuple[str, str, tuple[int, int] | None]]:
        """The recent tail band that proves recurrence for the current loop verdict."""
        return self._window[max(0, len(self._window) - self.loop_window):]

    def loop_reason(self) -> str | None:
        """``option_loop`` when the CURRENT tail is a closed loop of a few states/options.

        The semantic signature is hashed over position/party/bag/flags, so a warp ping
        that alternates two cells changes position every step and never trips
        ``decision_limit``.  This detector distinguishes a closed loop from durable
        progress using three requirements over the FULL claimed interval
        (``loop_window * loop_min_cycles``) PLUS a current-tail recurrence band:

        * the distinct **option** set is ``<= loop_distinct_limit``;
        * the CURRENT tail enters at most ``loop_signature_limit`` states that were not
          already seen earlier in the interval, and its newest decisions reopen no such
          state — a settled two-exit cycle may walk several tiles per side (more than four
          total states) but opens no new frontier, while a run that is still escaping must
          not be stopped on old recurrences; and
        * the recent tail holds ``>= loop_min_cycles`` GENUINE returns after LEAVING a
          state (a non-adjacent re-entry into a signature already seen earlier in the
          same tail), so ``0,0,1,1,0,0,1,1`` (revisited states) trips but monotone
          ``0,0,1,1,2,2,...`` (adjacent duplicates only, advancing) does not.

        Unrelated earlier history never leaks: the bound is the full interval (a
        ``128 distinct + 64 alternating`` sequence yields ``>= 130`` distinct option
        ids), and a drop-off into steady progress clears the recurrence band.
        """
        if len(self._window) != self._capacity:
            return None  # need the FULL claimed interval, not a tail
        distinct_options = {opt for opt, _, _ in self._window}
        if len(distinct_options) > self.loop_distinct_limit:
            return None
        distinct_sigs = {sig for _, sig, _ in self._window}

        # Recurrence on the CURRENT tail: count genuine returns-after-leaving.
        # A return is a non-adjacent re-entry: sig[i] when i>0 differs from sig[i-1]
        # AND sig[i] was already present before position i in the tail.
        band = self._loop_band()
        band_start = len(self._window) - len(band)
        tip_size = min(len(band), self.loop_signature_limit)
        tip = band[-tip_size:]
        earlier_sigs = {sig for _, sig, _ in self._window[:band_start]}
        # With loop_min_cycles=1 the band IS the window, so there is no earlier interval.
        # Use the prefix before the tip as the "already visited" reference there; a window
        # with no prefix cannot prove escape and keeps the remaining gates unchanged.
        reference_sigs = earlier_sigs or {sig for _, sig, _ in band[:-tip_size]}
        fresh_sigs = {sig for _, sig, _ in band if sig not in reference_sigs}
        if len(fresh_sigs) > self.loop_signature_limit:
            return None  # the tail is still opening unseen states -> not a closed loop
        if reference_sigs and any(sig not in reference_sigs for _, sig, _ in tip):
            # The newest decisions entered a state not seen earlier in the interval:
            # old recurrences alone must not stop a run that is still escaping.
            return None
        seen = set()
        returns = 0
        for idx, (_, sig, _) in enumerate(band):
            if idx > 0 and sig != band[idx - 1][1] and sig in seen:
                returns += 1
            else:
                seen.add(sig)
        if returns < self.loop_min_cycles:
            return None
        return (f"option_loop:options={len(distinct_options)},"
                f"sigs={len(distinct_sigs)},returns={returns},window={self._capacity}")

    @staticmethod
    def _has_map_return(
        entries: Iterable[tuple[str, str, tuple[int, int] | None]],
    ) -> bool:
        """True when one contiguous run of exact maps leaves a map and returns to it.

        A set of ``>1`` map identities is not enough: a one-way ``A -> B`` transition followed
        by a long ``B``-only loop also sees two maps.  Unknown identities split the evidence, so
        they can never bridge a departure and return into a cycle proof.
        """
        def closed(keys: list[tuple[int, int]]) -> bool:
            compact: list[tuple[int, int]] = []
            for key in keys:
                if not compact or compact[-1] != key:
                    compact.append(key)
            first: dict[tuple[int, int], int] = {}
            last: dict[tuple[int, int], int] = {}
            for index, key in enumerate(compact):
                first.setdefault(key, index)
                last[key] = index
            return any(last[key] - first[key] >= 2 for key in first)

        run: list[tuple[int, int]] = []
        for _, _, key in entries:
            if key is None:
                if closed(run):
                    return True
                run = []
            else:
                run.append(key)
        return closed(run)

    def map_cycle_proven(self, reason: str | None) -> bool:
        """True only when the matching detector evidence shows a departure and return.

        ``option_loop`` and ``alternating_without_progress`` can repeat choices on one map
        (menus, same-map edge hops) or cross one way into a new map and never return; only a
        verified return to the same exact map distinguishes a real map cycle.  For
        ``option_loop`` that return must appear in the same current recurrence band that proves
        the loop, so an old closed excursion followed by a single-map tail stays historical
        evidence only.  ``exit_cycle`` already requires the two-map block shape.
        """
        if not isinstance(reason, str):
            return False
        if reason.startswith("option_loop:"):
            # Keep the return evidence in the current recurrence band.  Extend its start
            # backwards only across map identities already present in that band, so a return
            # straddling the band boundary stays visible while an older excursion through a
            # map the current tail no longer visits remains historical only.
            band = self._loop_band()
            current_maps = {key for _, _, key in band if key is not None}
            start = len(self._window) - len(band)
            while start > 0 and self._window[start - 1][2] in current_maps:
                start -= 1
            return self._has_map_return(self._window[start:])
        if reason.startswith("alternating_without_progress:"):
            return self._has_map_return(self._hop_window)
        if reason.startswith("exit_cycle:"):
            maps = {key for _, _, key in self._cycle_window if key is not None}
            return len(maps) == 2
        return False

    def reset_window(self, *, now: float, iteration: int, clear_loop: bool = False) -> None:
        self.last_progress_at = now
        self.last_progress_iteration = iteration
        self.decisions_since_progress = 0
        self.menu_decisions_since_progress = 0
        self._verified_before = None
        # Loop evidence is cleared ONLY on durable-progress rearm / recovery arm, never on
        # a positional ping (which changes position yet is still a closed loop, issue #35).
        if clear_loop:
            self._window.clear()
            self._cycle_window.clear()
            self._hop_window.clear()

    @property
    def signature(self) -> str | None:
        return self._signature


def semantic_progress_signature(
    snapshot: Any, frame: Any | None = None, *, durable_only: bool = False,
) -> str:
    """Hash only the state classes that count as live-run progress.

    UI/menu/cursor changes intentionally do not count.  Battle frames have no battle block in the
    core snapshot, so their decision-relevant fingerprint is included as the battle-state marker.
    """

    state = getattr(snapshot, "map", None)
    avatar = getattr(state, "player", None)
    player = getattr(snapshot, "player", None)
    identity = getattr(state, "identity", None)
    position = None
    if avatar is not None and identity is not None:
        position = (
            getattr(identity, "group", None),
            getattr(identity, "number", None),
            getattr(avatar, "avatar_x", getattr(avatar, "x", None)),
            getattr(avatar, "avatar_y", getattr(avatar, "y", None)),
            getattr(avatar, "elevation", None),
        )
    elif player is not None:
        position = (
            getattr(player, "map_group", None),
            getattr(player, "map_num", None),
            getattr(player, "x", None),
            getattr(player, "y", None),
            None,
        )

    def dump(value: Any) -> Any:
        if hasattr(value, "model_dump"):
            return value.model_dump(mode="json")
        if isinstance(value, Mapping):
            return {str(key): dump(item) for key, item in value.items()}
        if isinstance(value, (list, tuple)):
            return [dump(item) for item in value]
        return value

    scene_id = getattr(frame, "scene_id", "") if frame is not None else ""
    payload = {
        "position": position,
        "party": dump(getattr(snapshot, "party", ())),
        "bag": dump(getattr(snapshot, "bag", ())),
        "flags": dump(getattr(snapshot, "flags", None)),
        "battle": (
            getattr(frame, "state_fingerprint", None)
            if isinstance(scene_id, str) and scene_id.startswith("battle.")
            else None
        ),
    }
    if durable_only:
        payload = {key: payload[key] for key in ("party", "bag", "flags")}
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()
