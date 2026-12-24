"""The goal as the runner sees it: ``GoalSource``, ``ObjectiveSession``, the scripted queue.

M3.2 (contracts v1.3). The objective file (``store.py``) and the tracker (``tracker.py``) existed;
this module puts them into the loop without making the loop wait for anyone.

* :class:`GoalView` / :class:`GoalSource`: what the ``Perceiver`` asks, per perception, for the goal
  id and the English one-liner the model sees. :class:`FixedGoal` adapts the old ``goal_id=``
  string.
* :class:`ObjectiveSession`: the store and tracker behind ONE consistent view per runner iteration.
  ``refresh()`` reads the file without raising and hands out typed warnings; ``observe(snapshot)``
  evaluates success probes against the current frame. A corrupt or stale file keeps the last valid
  objective (the store's rule) and becomes a warning, never a crash.
* :class:`ScriptedObjectiveSource`: a list of objectives advanced when the previous one's probes
  succeed, written through the same :class:`~.store.ObjectiveStore` (history included), so a
  scripted league-run plan runs without agent. File format: ``docs/objective-file.md`` section 9.

The source never makes a strategic decision: the operator-written plan queue advances only after the
current objective is satisfied at a safe point.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

from pokegent.games.gen3.firered.reader.schemas import StateSnapshot
from pokegent.games.gen3.firered.rom.wild import ROD_ITEMS
from pokegent.goals.dex_fallback import (
    MAX_FIELD_ROLLS,
    MAX_TARGET_ACTIONS,
    MAX_WILD_ATTEMPTS,
    DexFallback,
    FallbackUnavailable,
)
from pokegent.goals.models import Objective, probe_leaves
from pokegent.goals.store import ObjectiveStore, Proposal, StoreWarning
from pokegent.goals.story import StoryComplete, StoryFallback
from pokegent.goals.tracker import (
    MILESTONE_COMPLETED,
    ObjectiveTracker,
    ProgressEvent,
    ProgressSink,
    ReviewRequest,
)
from pokegent.goals.validate import Reason, ResolvedObjective, validate

#: bound of the objective line the model sees (``context["objective"]``)
SUMMARY_MAX_CHARS = 400
PLAN_STATE_SCHEMA = "objective-plan-state/1"
OBJECTIVE_REJECTION_CODES = frozenset(
    {"schema_invalid", "unreadable_file", "file_too_large", "stale_revision", "source_priority"}
)
_NON_REJECTION_CODES = frozenset(
    {"forbid_dropped", "expired", "history_unwritable", "file_missing", "session_error"}
)


def is_objective_rejection(warning: StoreWarning) -> bool:
    """Whether a warning represents an objective rejection visible to the operator."""
    if warning.code in _NON_REJECTION_CODES:
        return False
    return bool(warning.reasons) or warning.code in OBJECTIVE_REJECTION_CODES


def _plan_state_error(path: Path) -> PlanError:
    return PlanError(
        f"plan-state {path} has missing or mismatched plan fingerprint; "
        "delete or move it to start this plan fresh"
    )


def bound_summary(text: str, limit: int = SUMMARY_MAX_CHARS) -> str:
    """Cut ``text`` at a word boundary to ``limit`` characters (``...`` marks the cut)."""
    text = " ".join(text.split())
    if len(text) <= limit:
        return text
    cut = text[: max(1, limit - 3)]
    space = cut.rfind(" ")
    if space >= limit // 2:
        cut = cut[:space]
    return cut.rstrip(" ,;:.") + "..."


@dataclass(frozen=True)
class GoalView:
    """The goal at one instant: the id a frame carries, the line the model sees, the revision."""

    goal_id: str
    summary: str = ""
    revision: int = 0
    forbid: tuple[str, ...] = ()
    kind: str | None = None
    target_item: int | None = None
    target_quantity: int | None = None
    level_goals: tuple[tuple[int | None, int | None, int], ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "summary", bound_summary(self.summary))


@runtime_checkable
class GoalSource(Protocol):
    """``Perceiver`` asks this once per perception; ``None`` means goal-less."""

    def current(self) -> GoalView | None: ...


class FixedGoal:
    """Adapter for the pre-v1.3 call sites: a fixed ``goal_id`` string (no summary)."""

    def __init__(self, goal_id: str | None, summary: str = "", revision: int = 0) -> None:
        self.goal_id = goal_id
        self.summary = summary
        self.revision = revision

    def current(self) -> GoalView | None:
        if not self.goal_id:
            return None
        return GoalView(self.goal_id, self.summary, self.revision)


@dataclass(frozen=True)
class Refreshed:
    warnings: tuple[StoreWarning, ...] = ()
    events: tuple[ProgressEvent, ...] = ()
    changed: bool = False


@dataclass
class _Held:
    resolved: ResolvedObjective | None = None
    revision: int = 0


@dataclass
class _DexAttempts:
    actions: int = 0
    encounters: int = 0
    rolls: int = 0
    rock_used: bool = False
    in_battle: bool = False

    @property
    def exhausted(self) -> bool:
        return (
            self.actions >= MAX_TARGET_ACTIONS or self.encounters >= MAX_WILD_ATTEMPTS
            or self.rolls >= MAX_FIELD_ROLLS or self.rock_used
        )


def _retired_target(fallback, objective: Objective | None, capability: frozenset[str]):
    """Retire the exhausted ``dex_<species>`` target and return ``(fallback, entry)`` to undo it.

    The exclusion belongs to the one acquisition it replaces, not to the whole species: retiring
    only the ``(route map key, species, encounter_method)`` acquisition under the live capability
    signature leaves the same species reachable through another method (a rod on water, Surf,
    Rock Smash) and another route. ``None`` means this session's fallback does not own such a
    ledger, or the objective is not a dex target it can name.
    """
    if objective is None or not hasattr(fallback, "retire"):
        return None
    species = objective.objective_id.removeprefix("dex_")
    if not species.isascii() or not species.isdecimal():
        return None
    target = objective.target
    method = target.encounter_method
    route = None
    if target.map is not None:
        from pokegent.goals.validate import resolve_map

        try:
            route = resolve_map(target.map)
        except Exception:
            route = None
    fallback.retire(route, int(species), method, capability)
    return fallback, (route, int(species), method, capability)


class ObjectiveSession:
    """Store + tracker + script behind one per-iteration goal. Never raises, never blocks."""

    def __init__(
        self,
        store: ObjectiveStore,
        *,
        tracker: ObjectiveTracker | None = None,
        script: ScriptedObjectiveSource | None = None,
        fallback: DexFallback | StoryFallback | None = None,
        stuck_after: int = 120,
        churn_limit: int = 0,
        sink: ProgressSink | None = None,
    ) -> None:
        self.store = store
        # The tracker is driven through ``set_objective`` (not handed the store): the goal changes
        # at ``refresh()``, before the next perception, and not at some later ``update``.
        self.tracker = tracker if tracker is not None else ObjectiveTracker(
            stuck_after=stuck_after, churn_limit=churn_limit
        )
        if sink is not None:
            self.tracker.sink = sink
        self.script = script
        self.fallback = fallback
        self.fallback_error: str | None = None
        self._dex_attempts = _DexAttempts()
        self._last_snapshot: StateSnapshot | None = None
        self._story_complete_revision: int | None = None
        self._review_pending: tuple[str, int] | None = None
        self._reviews_requested = 0
        self._held = _Held()
        self._view: GoalView | None = None
        self._warned_seen = store.warning_count
        self._pending_script_completions: list[tuple[str, int]] = []
        self._started = False
        self._hold_waiting_reason: str | None = None
        self._rejection: str | None = None
        self._achieved: str | None = None
        self.revisions_seen: list[int] = []

    # -- the GoalSource the Perceiver reads ----------------------------------------------

    def current(self) -> GoalView | None:
        return self._view

    def story_facts(self, snapshot: StateSnapshot) -> dict | None:
        """Read-only even when an operator goal suppresses fallback admission."""
        return self.fallback.facts(snapshot) if isinstance(self.fallback, StoryFallback) else None

    def objective_source(self) -> Callable[[str | None], ResolvedObjective | None]:
        """The field builder's objective source: the resolved objective of THIS iteration's view."""

        def source(goal_id: str | None) -> ResolvedObjective | None:
            held = self._held.resolved
            if goal_id is None or held is None or held.objective.objective_id != goal_id:
                return None
            return held

        return source

    # -- state the runner asks about -----------------------------------------------------

    @property
    def objective(self) -> Objective | None:
        held = self._held.resolved
        return held.objective if held else None

    @property
    def done(self) -> bool:
        """The active objective is achieved or ended early."""
        obj = self.objective
        return obj is not None and self.tracker.done

    @property
    def hold_waiting_reason(self) -> str | None:
        """Why an unmet RAM-only hold has no useful input to offer."""
        return self._hold_waiting_reason

    @property
    def completed(self) -> bool:
        return self.tracker.completed

    def attach_sink(self, sink: ProgressSink) -> None:
        if self.tracker.sink is None:
            self.tracker.sink = sink

    # -- start of an iteration -----------------------------------------------------------

    def refresh(self) -> Refreshed:
        """Read the file (cheap: an ``os.stat`` unless it changed), switch the tracker on a new
        revision, and fix the view for this iteration. Never raises."""
        events: list[ProgressEvent] = []
        try:
            if not self._started:
                self._started = True
                if self.script is not None:
                    self.script.start()
            self.store.current()  # polls; a bad file becomes a warning and the last objective stays
            resolved = self.store.resolved()
            events = self._switch(resolved)
        except Exception as exc:  # the loop must survive anything the file system does
            warning = StoreWarning(
                "session_error", f"{type(exc).__name__}: {exc}"[:300], "", self._held.revision
            )
            return Refreshed((warning,), ())
        warnings = self.store.warnings_since(self._warned_seen)
        self._warned_seen = self.store.warning_count
        rejected = [warning for warning in warnings if is_objective_rejection(warning)]
        if rejected and self._held.resolved is None:
            warning = rejected[-1]
            field = warning.reasons[0].field if warning.reasons else "objective"
            self._rejection = f"objective rejected: {warning.code} {field}".rstrip()
        elif resolved is not None:
            self._rejection = None
        self._view = self._make_view()
        if resolved is not None:
            self._story_complete_revision = None
            self.fallback_error = None
            self._achieved = None
        return Refreshed(warnings, tuple(events), changed=bool(events))

    def _switch(self, resolved: ResolvedObjective | None) -> list[ProgressEvent]:
        held = self._held
        new_rev = resolved.objective.revision if resolved else 0
        same = ((held.resolved is None) == (resolved is None) and held.revision == new_rev
                and (resolved is None or held.resolved.objective.objective_id
                     == resolved.objective.objective_id))
        if same:
            return []
        events = self.tracker.set_objective(resolved)
        self._held = _Held(resolved, new_rev)
        self._dex_attempts = _DexAttempts()
        if isinstance(self.fallback, DexFallback) and not (
            resolved is not None and resolved.objective.set_by == "fallback:dex"
        ):
            # An external replan (a new objective revision, an agent objective, or a cleared
            # file) rearms every retired acquisition, so the next ranking can consider them all
            # again. The session's own fallback rotation keeps its retirement: that ledger is
            # what stops the same acquisition from returning.
            self.fallback.rearm()
        self._review_pending = None
        self._hold_waiting_reason = None
        if new_rev:
            self.revisions_seen.append(new_rev)
        return events

    def current_for(self, snapshot: StateSnapshot) -> GoalView | None:
        """The view for a frame built from ``snapshot``: achieved is said at once."""
        if self._view is None or self.done or not self.tracker.met_in(snapshot):
            return self._view
        return self._make_view(done=True)

    def _make_view(self, done: bool = False) -> GoalView | None:
        resolved = self._held.resolved
        if resolved is None:
            note = self._rejection or self._achieved
            return GoalView("", note) if note else None
        obj = resolved.objective
        summary = obj.summary(resolved.target.what)
        if done or self.done:
            # Without kind and item: nothing is missing any more and nothing serves it.
            summary = f"Objective achieved, waiting for the next one. Was: {summary}"
            return GoalView(obj.goal_id, summary, obj.revision, obj.forbid)
        return GoalView(
            obj.goal_id,
            summary,
            obj.revision,
            obj.forbid,
            kind=obj.kind,
            target_item=resolved.target.item,
            target_quantity=resolved.target.until or resolved.target.quantity,
            level_goals=tuple(
                (getattr(p, "personality", None), getattr(p, "slot", None), p.min_level)
                for p in obj.success_probes
                if p.kind in ("party_level", "mon_level")
            ),
        )

    # -- after a perception --------------------------------------------------------------

    def record_dex_action(self, frame, option, result) -> None:
        """Called after every action."""
        if self._achieved and result.inputs_applied and frame.scene_id.startswith("field."):
            # That decision has said it. Pages of text before it are turned without being read.
            self._achieved = None
        self._note_talk(option, result)
        obj = self.objective
        if (
            not isinstance(self.fallback, DexFallback) or obj is None
            or obj.set_by != "fallback:dex" or obj.revision != frame.goal_revision
            or obj.objective_id != frame.goal_id or not result.inputs_applied
        ):
            return
        self._dex_attempts.actions += 1
        method = obj.target.encounter_method
        if option is None:
            return
        if (
            method in ROD_ITEMS and option.executor_ref == "field.fish"
            and option.executor_args.get("item_id") == ROD_ITEMS[method]
        ) or (method in {"land", "water"} and option.executor_ref == "field.walk_in_grass"
              and option.facts.get("serves_goal") is True):
            self._dex_attempts.rolls += 1
        target = option.facts.get("target")
        if (
            method == "rock_smash" and isinstance(target, Mapping)
            and target.get("role") == "rock_smash" and option.facts.get("serves_goal") is True
            and result.verified_outcome is True
        ):
            self._dex_attempts.rock_used = True

    def _note_talk(self, option, result) -> None:
        """A verified talk counts at once: a short dialog may be over before the next perception."""
        target = option.facts.get("target") if option is not None else None
        if (not isinstance(target, Mapping) or target.get("kind") != "npc"
                or result.verified_outcome is not True or self._last_snapshot is None):
            return
        player, who = self._last_snapshot.player, target.get("local_id")
        if player is not None and isinstance(who, int):
            self.tracker.talked_to((player.map_group, player.map_num), who)

    def _exhausted_dex(self, snapshot: StateSnapshot) -> Objective | None:
        obj = self.objective
        if (
            not isinstance(self.fallback, DexFallback) or obj is None
            or obj.set_by != "fallback:dex"
        ):
            return None
        attempts = self._dex_attempts
        method = obj.target.encounter_method
        if snapshot.usable and method in {"land", "water", "rock_smash"}:
            battle = getattr(snapshot, "battle", None)
            active = bool(battle and battle.active)
            resolved = self._held.resolved
            player = snapshot.player
            if (active and not attempts.in_battle and battle.kind == "wild"
                    and getattr(battle, "valid", True) and player is not None
                    and resolved.target.map_key == (player.map_group, player.map_num)):
                attempts.encounters += 1
                if method == "rock_smash":
                    attempts.rock_used = True
            attempts.in_battle = active
        return obj if attempts.exhausted and not self.tracker.done else None

    def observe(
        self, snapshot: StateSnapshot, *, safe_boundary: bool = False,
        clear_completed: bool = False,
    ) -> tuple[ProgressEvent, ...]:
        """Evaluate the objective's success probes on a fresh snapshot."""
        self._story_complete_revision = None
        self._last_snapshot = snapshot
        try:
            events = self.tracker.update(snapshot)
        except Exception:  # a tracker bug must not stop the game; the file stays the truth
            return ()
        if self.script is not None and not self.tracker.completed:
            # A later fresh frame (including an unusable one) invalidates a pending handoff;
            # completion must be observed again before the script can take ownership.
            self._pending_script_completions.clear()
        self._hold_waiting_reason = None
        obj = self.objective
        if obj is not None and obj.kind == "hold" and not self.tracker.done:
            resolved = self._held.resolved
            probes = resolved.probes if resolved is not None else ()
            if probes and all(
                leaf.kind in ("flag", "var", "var_at_least")
                for leaf in probe_leaves(probes)
            ):
                self._hold_waiting_reason = (
                    "hold objective has only unmet RAM probes; no input can satisfy "
                    + ", ".join(probe.label() for probe in probes)
                )
        if self.script is not None:
            for event in events:
                if event.type == MILESTONE_COMPLETED and event.details.get("completed"):
                    completion = (
                        str(event.details.get("objective_id")),
                        int(event.details.get("revision", 0)),
                    )
                    if completion not in self._pending_script_completions:
                        self._pending_script_completions.append(completion)
            if safe_boundary:
                pending = self._pending_script_completions
                self._pending_script_completions = []
                for objective_id, revision in pending:
                    self.script.completed(objective_id, revision)
        if safe_boundary and snapshot.usable and self.tracker.completed:
            objective = self.objective
            if objective is not None:
                committed = self.store.commit_completion(
                    objective_id=objective.objective_id,
                    expected_revision=objective.revision,
                    clear_completed=clear_completed,
                )
                if committed and clear_completed:
                    what = self._held.resolved.target.what
                    self._achieved = f"none set (achieved: {objective.summary(what)})"
                    events += self.refresh().events
                elif not committed and clear_completed and self.fallback is not None:
                    current = self.store.current()
                    if current is not None and current.revision == objective.revision:
                        self.fallback_error = "completion not durable; fallback withheld"
        exhausted = self._exhausted_dex(snapshot)
        if safe_boundary and snapshot.usable and self.fallback is not None:
            events += self._fallback_after_observe(
                snapshot, replace_exhausted=exhausted if clear_completed else None,
            )
        return events

    def _fallback_after_observe(
        self, snapshot: StateSnapshot, *, replace_exhausted: Objective | None = None,
    ) -> tuple[ProgressEvent, ...]:
        revision = self.store.revision()
        current = self.store.current()
        if replace_exhausted is None:
            if current is not None:
                return ()
        elif current != replace_exhausted or current.revision != revision:
            return ()
        script = self.script
        if script is not None and (script.stopped or
                len(script.status()["completed_ids"]) != len(script.plan)):
            self.fallback_error = "objective plan pending or rejected; fallback withheld"
            return ()
        if self._rejection or self.store.expired():
            self.fallback_error = "objective rejected or expired; supply an explicit objective"
            return ()
        retired = _retired_target(self.fallback, replace_exhausted, self._dex_capability_snapshot())
        if replace_exhausted is not None and retired is None:
            return ()
        try:
            proposal = self.fallback.from_snapshot(snapshot)
            result = self.store.propose({**proposal, "revision": revision + 1},
                                        expected_revision=revision)
            if not result.accepted:
                if retired is not None:
                    # The ranking was run against a retirement that never reached the file: a
                    # rejected or superseded proposal must not keep hiding that target.
                    retired[0].release(*retired[1])
                if self.store.revision() == revision:
                    self.fallback_error = "fallback proposal rejected; supply an explicit objective"
                return ()
            return self.refresh().events
        except StoryComplete:
            self.fallback_error = None
            self._story_complete_revision = revision
        except FallbackUnavailable as exc:
            if retired is not None:
                # The rotation never committed (the ranking named no candidate), so the tentative
                # retirement is given back: an uncommitted rotation must not hide future
                # candidates. The diagnosis below distinguishes genuine exhaustion.
                retired[0].release(*retired[1])
            self.fallback_error = str(exc)
        except Exception:
            if retired is not None:
                # An unexpected ranking/propose failure left no replacement committed either.
                retired[0].release(*retired[1])
            self.fallback_error = "fallback facts unavailable; supply an explicit objective"
        return ()

    def _dex_capability_snapshot(self) -> frozenset[str]:
        """The live encounter capabilities the ranking keys a retirement by (rods, Surf, moves)."""
        from pokegent.navigation.capabilities import from_snapshot

        snapshot = self._last_snapshot
        if snapshot is None or not getattr(snapshot, "usable", False):
            return frozenset()
        try:
            caps = from_snapshot(snapshot)
        except Exception:
            return frozenset()
        return frozenset(caps.capabilities) | frozenset(
            rod for rod, item in ROD_ITEMS.items() if item in caps.items
        )

    def story_complete_if_current(self) -> bool:
        """Recheck the observed empty-store revision after callbacks, before terminal pause."""
        revision = self._story_complete_revision
        if revision is None:
            return False
        refreshed = self.refresh()
        if any(warning.code == "session_error" for warning in refreshed.warnings):
            self._story_complete_revision = None
            self.fallback_error = "story authority unavailable; supply an explicit objective"
            return False
        script = self.script
        return (self._story_complete_revision == revision
                and self.store.current() is None and self.store.revision() == revision
                and not self._rejection and not self.store.expired()
                and (script is None or (not script.stopped and
                     len(script.status()["completed_ids"]) == len(script.plan))))

    @property
    def review_pending(self) -> bool:
        obj = self.objective
        return obj is not None and self._review_pending == (obj.objective_id, obj.revision)

    def take_reviews(self) -> list[ReviewRequest]:
        requests = list(self.tracker.reviews)
        self.tracker.reviews.clear()
        self._reviews_requested = min((1 << 31) - 1, self._reviews_requested + len(requests))
        obj = self.objective
        if obj is not None and any((r.objective_id, r.revision) == (obj.objective_id, obj.revision)
                                   for r in requests):
            self._review_pending = (obj.objective_id, obj.revision)
        return requests

    def superseded(self) -> bool:
        """A newer valid revision is in the file than the one this iteration runs under (the
        script just advanced, or agent wrote one): the runner re-perceives instead of acting."""
        try:
            current = self.store.current()  # None when expired: not newer than what we hold
            return current is not None and current.revision > self._held.revision
        except Exception:
            return False

    # -- inspection ----------------------------------------------------------------------

    def snapshot(self) -> dict[str, Any]:
        """The ``objective`` block of ``summary.json``."""
        obj = self.objective
        doc: dict[str, Any] = {
            "file": str(self.store.path),
            "active": (
                None
                if obj is None
                else {
                    "objective_id": obj.objective_id,
                    "revision": obj.revision,
                    "kind": obj.kind,
                    "set_by": obj.set_by,
                    **(
                        {"navigation_reason": self._held.resolved.navigation_reason}
                        if self._held.resolved is not None
                        and self._held.resolved.navigation_reason is not None
                        else {}
                    ),
                }
            ),
            "review_pending": self.review_pending,
            "reviews_requested": self._reviews_requested,
            "completed": self.tracker.completed,
            "done": self.done,
            "revisions_seen": list(self.revisions_seen),
            "warnings": [w.as_dict() for w in list(self.store.warnings)[-10:]],
            "warnings_total": self.store.warning_count,
        }
        if self.script is not None:
            doc["script"] = self.script.status()
        return doc


# -- the scripted queue ---------------------------------------------------------------------------

PLAN_SCHEMA = "objective-plan/1"
MAX_PLAN_ENTRIES = 64


class PlanError(ValueError):
    """The plan file is unusable; ``reasons`` are the machine-readable validation reasons."""

    def __init__(self, message: str, reasons: Sequence[Reason] = ()) -> None:
        super().__init__(message)
        self.reasons = tuple(reasons)


def _entry_with_revision(entry: Mapping[str, Any], revision: int, set_by: str) -> dict[str, Any]:
    data = dict(entry)
    data["revision"] = revision
    data.setdefault("set_by", set_by)
    return data


def load_plan(
    source: str | Path | Mapping[str, Any] | Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """The objectives of a plan, checked: a file ``{"schema_version": "objective-plan/1",
    "objectives": [...]}`` (or a bare JSON list), or an in-memory list. Every entry must validate
    as an objective (map names resolve, probes are well-formed); ``revision`` may be omitted
    (the queue numbers them) and ``set_by`` defaults to ``script``. Raises :class:`PlanError`."""
    if isinstance(source, (str, Path)):
        try:
            raw = json.loads(Path(source).expanduser().read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise PlanError(f"cannot read the plan {source}: {type(exc).__name__}") from None
    else:
        raw = source if isinstance(source, Mapping) else list(source)
    if isinstance(raw, Mapping):
        if raw.get("schema_version", PLAN_SCHEMA) != PLAN_SCHEMA:
            raise PlanError(f"unsupported plan schema {raw.get('schema_version')!r}")
        unknown = sorted(set(raw) - {"schema_version", "objectives", "note"})
        if unknown:
            raise PlanError(f"unknown plan keys {unknown}")
        raw = raw.get("objectives")
    if not isinstance(raw, list) or not raw:
        raise PlanError("the plan must be a non-empty list of objectives")
    if len(raw) > MAX_PLAN_ENTRIES:
        raise PlanError(f"a plan holds at most {MAX_PLAN_ENTRIES} objectives")
    entries: list[dict[str, Any]] = []
    seen: set[str] = set()
    for index, entry in enumerate(raw):
        if not isinstance(entry, Mapping):
            raise PlanError(f"entry {index} is not an object")
        data = _entry_with_revision(entry, 1, "script")
        verdict = validate(data)
        if not verdict.ok or verdict.objective is None:
            detail = "; ".join(f"{r.code} {r.field}: {r.detail}" for r in verdict.reasons)[:300]
            raise PlanError(f"entry {index} is not a valid objective: {detail}", verdict.reasons)
        oid = verdict.objective.objective_id
        if oid in seen:
            raise PlanError(f"entry {index}: objective_id {oid!r} appears twice")
        seen.add(oid)
        entries.append({k: v for k, v in entry.items()})
    return entries


class ScriptedObjectiveSource:
    """A list of objectives, each proposed to the store when the previous one's probes succeeded.

    The queue is a stand-in for agent in scripted runs and tests; it uses
    ``ObjectiveStore.propose`` so the file and the history look exactly as if agent had written
    them (``set_by`` says ``script``). Revisions are assigned at proposal time
    (``store.revision() + 1``) unless an entry names a larger one. It never skips.
    Resuming: when the store
    already holds an objective of the plan, the script continues after it; a foreign objective is
    left alone.
    """

    def __init__(
        self,
        store: ObjectiveStore,
        plan: str | Path | Sequence[Mapping[str, Any]],
        *,
        set_by: str = "script",
    ) -> None:
        self.store = store
        self.plan = load_plan(plan)
        self.set_by = set_by
        self.plan_fingerprint = _plan_fingerprint(self.plan)
        self._state_path = self.store.path.with_name(self.store.path.name + ".plan-state.json")
        self._completed_ids = self._load_state()
        self.position = self._next_pending()  # the index of the NEXT entry to propose
        self.proposed: list[tuple[str, int]] = []  # (objective_id, revision) in order
        self.rejected: list[dict[str, Any]] = []  # typed rejections (the script then stops)
        self.stopped = False

    def _load_state(self) -> set[str]:
        try:
            data = json.loads(self._state_path.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                return set()
            if data.get("schema_version") != PLAN_STATE_SCHEMA:
                return set()
            if data.get("plan_fingerprint") != self.plan_fingerprint:
                raise _plan_state_error(self._state_path)
            completed = data.get("completed_ids", [])
            if not isinstance(completed, list):
                return set()
            ids = {str(entry["objective_id"]) for entry in self.plan}
            return {str(item) for item in completed if str(item) in ids}
        except PlanError:
            raise
        except (OSError, ValueError, TypeError, KeyError):
            return set()

    def _save_state(self) -> None:
        from pokegent.goals.store import atomic_write_json

        atomic_write_json(
            self._state_path,
            {
                "schema_version": PLAN_STATE_SCHEMA,
                "plan_fingerprint": self.plan_fingerprint,
                "completed_ids": [
                    entry["objective_id"]
                    for entry in self.plan
                    if entry["objective_id"] in self._completed_ids
                ],
            },
        )

    def _next_pending(self) -> int:
        return next(
            (
                index
                for index, entry in enumerate(self.plan)
                if entry["objective_id"] not in self._completed_ids
            ),
            len(self.plan),
        )

    def _entry_set_by(self, index: int) -> str:
        return str(self.plan[index].get("set_by", self.set_by))

    # -- driving -------------------------------------------------------------------------

    def start(self) -> Proposal | None:
        """Propose the first entry if the store is empty; resume after a known objective."""
        current = self.store.current()
        if current is None:
            self.position = self._next_pending()
            return self._propose_next()
        ids = [e["objective_id"] for e in self.plan]
        if current.objective_id in ids:
            if current.set_by != self._entry_set_by(ids.index(current.objective_id)):
                self.stopped = True  # agent/operator owns the file, even if the id is in this plan
                return None
            if current.objective_id in self._completed_ids:
                self.position = self._next_pending()
                return self._propose_next()
            self.position = ids.index(current.objective_id) + 1
        else:
            self.stopped = True  # a foreign objective is agent's (or the operator's): hands off
        return None

    def completed(self, objective_id: str, revision: int) -> Proposal | None:
        """The tracker reports ``objective_id`` complete: propose the next entry (if the file still
        holds that revision; a newer foreign revision is never overwritten)."""
        if self.stopped:
            return None
        current = self.store.current()
        if current is None or current.objective_id != objective_id or current.revision != revision:
            return None
        ids = [e["objective_id"] for e in self.plan]
        if objective_id not in ids:
            return None
        if current.set_by != self._entry_set_by(ids.index(objective_id)):
            return None
        if ids.index(objective_id) + 1 != self.position:
            return None
        if objective_id in self._completed_ids:
            return None
        if not self.store.commit_completion(objective_id=objective_id, expected_revision=revision):
            return None
        self._completed_ids.add(objective_id)
        self.position = self._next_pending()
        self._save_state()
        return self._propose_next()

    def _propose_next(self) -> Proposal | None:
        if self.position >= len(self.plan):
            return None
        entry = self.plan[self.position]
        floor = self.store.revision() + 1
        wanted = entry.get("revision")
        revision = max(floor, wanted) if isinstance(wanted, int) else floor
        result = self.store.propose(_entry_with_revision(entry, revision, self.set_by))
        if result.accepted:
            self.proposed.append((entry["objective_id"], revision))
            self.position += 1
        else:
            self.rejected.append({"index": self.position, **result.as_dict()})
            self.stopped = True
        return result

    @property
    def exhausted(self) -> bool:
        return self.position >= len(self.plan)

    def status(self) -> dict[str, Any]:
        return {
            "total": len(self.plan),
            "position": self.position,
            "plan_fingerprint": self.plan_fingerprint,
            "completed_ids": [
                entry["objective_id"]
                for entry in self.plan
                if entry["objective_id"] in self._completed_ids
            ],
            "exhausted": self.exhausted,
            "stopped": self.stopped,
            "proposed": [{"objective_id": o, "revision": r} for o, r in self.proposed],
            "rejected": self.rejected,
        }


def _plan_fingerprint(plan: Sequence[Mapping[str, Any]]) -> str:
    """Stable identity for the plan contents, independent of JSON key order."""
    encoded = json.dumps(list(plan), sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return "sha256:" + hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def validate_plan_state(plan: Sequence[Mapping[str, Any]], state_path: str | Path) -> None:
    path = Path(state_path)
    if not path.is_file():
        return
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    if not isinstance(data, dict) or data.get("plan_fingerprint") != _plan_fingerprint(plan):
        raise _plan_state_error(path)


__all__ = [
    "MAX_PLAN_ENTRIES",
    "PLAN_SCHEMA",
    "SUMMARY_MAX_CHARS",
    "FixedGoal",
    "GoalSource",
    "GoalView",
    "ObjectiveSession",
    "PlanError",
    "Refreshed",
    "ScriptedObjectiveSource",
    "bound_summary",
    "load_plan",
    "validate_plan_state",
]
