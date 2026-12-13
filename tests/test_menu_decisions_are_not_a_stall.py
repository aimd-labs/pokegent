"""Menu and dialog decisions are work: only a field grind may spend the field budget.

A live run walked the start menu, the party list and a bag page, cancelled out and closed the
menu again.  None of those decisions changes position, party, bag or flags, so
``ProgressMonitor``'s semantic signature stayed constant for the whole round trip while
``decision_limit`` counted every press against the same bound as a field grind.  At the 8th
menu press the runner escalated ``E_NO_PROGRESS`` with ``reason: "decision_limit:8"``, the
supervisor rolled the run over and the successor resumed *inside* the menu that had tripped
the guard, so the same round trip could repeat.

The bounds have to stay; they must be spent where the fingerprint can observe work.

Cross-scene semantics asserted here:

* a **menu** decision (start menu, party, bag, move list) spends its own larger
  ``menu_decision_limit`` (24) and reports ``menu_limit:<n>`` - it can never retire the field
  budget, which it can never prove either;
* a **field** decision (``field.free``) spends ``decision_limit`` (8) and reports
  ``decision_limit:<n>``;
* a decision in a scene the monitor does not track (dialogs, battles) spends nothing;
* durable progress (executor-proven change to position/party/bag/flags) clears both;
* verified repeatable field work (a cast) clears the **field** budget only - it is evidence
  about the field, never about a menu, so it cannot launder a menu round trip;
* a genuine repeating open/cancel cycle stays bounded by the per-option ineffective guard,
  which is independent of the decision budgets.

The frames below are what a real run shows: full option sets, a cursor that moves, scene ids
that change, and a ``state_fingerprint`` that stays constant the whole way through - because
a menu moves no position, party, bag or flag.  No ROM, provider, emulator, wall clock or live
run identifier is involved.
"""

from test_probe_primitives import snapshot

from pokegent.actions._exec.models import ActionResult, ActionStatus
from pokegent.events import EventType, MemoryEventLog
from pokegent.loop import PauseOnEscalation, Runner, RunnerConfig, RunStatus
from pokegent.options.models import ChoiceResult, DecisionFrame, Legality, Option
from pokegent.pipeline import Perception, PerceptionKind
from pokegent.state.scenes import SceneResult

FINGERPRINT = "sha256:" + "0" * 64  # constant: menus change no durable state

START_MENU = ("open_start", "start:pokemon", "start:bag", "start:save", "start:exit")
PARTY_MENU = (
    "party:slot1",
    "party:slot2",
    "party:slot3",
    "party:slot4",
    "party:slot5",
    "party:cancel",
)
BAG_MENU = ("bag:potion", "bag:pokeball", "bag:repel", "bag:cancel")
FIELD_MENU = ("walk:n", "walk:s", "walk:e", "walk:w", "face:n")


class _ScriptedDecider:
    """Takes the option the script names; records every frame it was offered."""

    supervisor_control = False
    external_control = False

    def __init__(self):
        self.frames = []

    def decide(self, frame):
        self.frames.append(frame)
        return ChoiceResult(
            option_id=frame.context["scripted_choice"], provider_id="agent", model_id="m1"
        )


class _Executor:
    """Applied, yet no durable change: exactly a menu round trip.

    ``unverified_ids`` names options the executor applies but cannot verify, so a decision is
    still spent and counted without producing evidence of work - the shape of an action whose
    effect the run cannot confirm.
    """

    actor = None
    last_emulator_frame = None
    perceiver = True
    executors = {}

    def __init__(self, unverified_ids=()):
        self.calls = 0
        self.unverified_ids = frozenset(unverified_ids)

    def execute(self, frame, option_id):
        self.calls += 1
        return ActionResult(
            status=ActionStatus.APPLIED,
            option_id=option_id,
            progressed=False,
            verified_outcome=option_id not in self.unverified_ids,
        )


class _ScriptedPerceiver:
    """One real run shape after another: scene, full menu, cursor, choice, position.

    A step is ``(scene_id, choice, executor_ref[, position[, option_ids]])``.  The chosen
    option is the cursor: ``context["cursor"]`` is its index in the menu the frame offers, and
    a step that moves the player produces executor-proven durable progress on the next
    perception.  Menu and dialog steps keep the position, so the fingerprint stays constant -
    which is exactly what the monitor sees in a live menu round trip.
    """

    def __init__(self, script):
        self.script = script
        self.seq = 0

    @staticmethod
    def _step(step):
        scene_id, choice, executor_ref = step[0], step[1], step[2]
        position = step[3] if len(step) > 3 else (0, 0)
        options = step[4] if len(step) > 4 else (choice,)
        return scene_id, choice, executor_ref, position, options

    def goal_view(self):
        return None

    def perceive(self, decision_id, *_args, **_kwargs):
        scene_id, choice, executor_ref, (x, y), option_ids = self._step(
            self.script[self.seq % len(self.script)]
        )
        self.seq += 1
        snap = snapshot()
        assert snap is not None
        if x or y:
            assert snap.player is not None
            snap = snap.model_copy(
                update={"player": snap.player.model_copy(update={"x": x, "y": y})}
            )
        cursor = option_ids.index(choice)
        frame = DecisionFrame(
            decision_id=str(decision_id),
            run_id="synthetic",
            snapshot_seq=self.seq,
            scene_id=scene_id,
            scene_confidence=1,
            goal_id=None,
            goal_revision=None,
            state_fingerprint=FINGERPRINT,
            context={"cursor": cursor, "scripted_choice": choice},
            options=tuple(
                Option(
                    id=option_id,
                    label=option_id,
                    legality=Legality.LEGAL,
                    executor_ref=executor_ref,
                    executor_args={},
                )
                for option_id in option_ids
            ),
        )
        return Perception(
            PerceptionKind.READY, snap, SceneResult(scene_id=scene_id, confidence=1), frame
        )


def _run(perceiver, *, max_steps=40, no_progress_limit=8, unverified_ids=()):
    events = MemoryEventLog("synthetic")
    decider = _ScriptedDecider()
    runner = Runner(
        decider=decider,
        executor=_Executor(unverified_ids),
        events=events,
        perceiver=perceiver,
        escalation=PauseOnEscalation(),
        config=RunnerConfig(max_steps=max_steps, no_progress_limit=no_progress_limit),
    )
    return runner.run(), events, decider


def _stuck(events):
    return events.of_type(EventType.PROGRESS_STUCK)[-1]


def _tracked_menu_frames(decider):
    """Frames the monitor tracks as menus (start menu, party, bag) - dialogs are untracked."""
    return [
        frame
        for frame in decider.frames
        if frame.scene_id != "field.free" and not frame.scene_id.startswith("dialog.")
    ]


# -- a real field -> start menu -> party -> bag -> dialog -> field round trip is not a stall --


ROUND_TRIP = [
    # Two field presses that do not leave the tile the fingerprint already shows.
    ("field.free", "walk:n", "field.step", (0, 0), FIELD_MENU),
    ("field.free", "walk:s", "field.step", (0, 0), FIELD_MENU),
    # The start menu opens; the agent goes to the party, browses it and cancels back out.
    ("menu.start", "start:pokemon", "field.menu", (0, 0), START_MENU),
    ("party.list", "party:slot1", "field.menu", (0, 0), PARTY_MENU),
    ("party.list", "party:slot3", "field.menu", (0, 0), PARTY_MENU),
    ("party.list", "party:slot5", "field.menu", (0, 0), PARTY_MENU),
    ("party.list", "party:cancel", "field.menu", (0, 0), PARTY_MENU),
    ("menu.start", "start:bag", "field.menu", (0, 0), START_MENU),
    ("bag.items", "bag:potion", "field.menu", (0, 0), BAG_MENU),
    ("bag.items", "bag:cancel", "field.menu", (0, 0), BAG_MENU),
    ("menu.start", "start:exit", "field.menu", (0, 0), START_MENU),
    # A dialog the agent has to advance, then a real step in the overworld.
    ("dialog.yes_no", "advance_text", "dialog.advance_text", (0, 0)),
    ("dialog.yes_no", "acknowledge", "dialog.advance_text", (0, 0)),
    ("field.free", "walk:e", "field.step", (1, 0), FIELD_MENU),  # durable: position changed
    # Straight back into the menus: no single scene class is stuck.
    ("menu.start", "start:pokemon", "field.menu", (1, 0), START_MENU),
    ("party.list", "party:slot2", "field.menu", (1, 0), PARTY_MENU),
    ("party.list", "party:cancel", "field.menu", (1, 0), PARTY_MENU),
    ("menu.start", "start:exit", "field.menu", (1, 0), START_MENU),
    ("field.free", "walk:e", "field.step", (2, 0), FIELD_MENU),  # durable: position changed
    ("field.free", "walk:n", "field.step", (2, 0), FIELD_MENU),
]


def test_field_menu_party_bag_dialog_round_trip_does_not_trip_the_field_limit():
    summary, events, decider = _run(_ScriptedPerceiver(ROUND_TRIP), max_steps=len(ROUND_TRIP))

    # Before the fix this died on the 8th menu press with reason "decision_limit:8".
    assert summary.status is RunStatus.MAX_STEPS
    assert not events.of_type(EventType.PROGRESS_STUCK)

    # The frames were real menus, not one id rotating: distinct scenes, distinct option sets,
    # a cursor that moved, and a durable fingerprint that never changed.
    menu = _tracked_menu_frames(decider)
    assert len(menu) >= 12
    assert {frame.scene_id for frame in menu} == {"menu.start", "party.list", "bag.items"}
    assert {len(frame.options) for frame in menu} == {4, 5, 6}
    assert len({frame.context["cursor"] for frame in menu}) >= 3
    assert {frame.state_fingerprint for frame in decider.frames} == {FINGERPRINT}
    # The dialog really was in the run, and cursors moved inside one unchanged option set.
    assert "dialog.yes_no" in {frame.scene_id for frame in decider.frames}
    party_cursors = [
        frame.context["cursor"] for frame in menu if frame.scene_id == "party.list"
    ]
    assert party_cursors == [0, 2, 4, 5, 1, 5]


def test_untracked_dialog_decisions_do_not_prespend_the_field_budget():
    """A dialog is not tracked by the monitor, so it must not spend the field budget.

    Guard for the call site's gate (``_progress_tracks_scene``): the menu/field split only
    gives tracked scenes a budget; an untracked scene must keep spending nothing at all.
    """
    script = [("dialog.yes_no", f"advance_{n}", "dialog.advance_text") for n in range(10)]
    script += [
        ("field.free", "walk:n", "field.step", (0, 0), FIELD_MENU),
        ("field.free", "walk:s", "field.step", (0, 0), FIELD_MENU),
        ("field.free", "walk:n", "field.step", (0, 0), FIELD_MENU),
    ]
    summary, events, _ = _run(_ScriptedPerceiver(script), max_steps=len(script))

    assert summary.status is RunStatus.MAX_STEPS
    assert not events.of_type(EventType.PROGRESS_STUCK)


# -- the bounds still exist, they are just spent per scene class -----------------------------


def test_durable_progress_retires_the_menu_budget():
    """Cross-scene: menu work before a proven change must not count against the next one.

    Six menu round trips separated by real steps would be 24 menu decisions, but each step
    proves durable progress, so the menu budget starts over every time and the run goes on.
    """
    script = []
    for step in range(6):
        x = step
        script.extend(
            ("party.list", option_id, "field.menu", (x, 0), PARTY_MENU) for option_id in PARTY_MENU
        )
        script.append(("field.free", "walk:e", "field.step", (x + 1, 0), FIELD_MENU))
    summary, events, _ = _run(_ScriptedPerceiver(script), max_steps=len(script) + 2)

    assert summary.status is RunStatus.MAX_STEPS
    assert not events.of_type(EventType.PROGRESS_STUCK)


def test_wide_menu_navigation_still_stops_on_the_menu_budget():
    cycle = [
        ("party.list", option_id, "field.menu", (0, 0), PARTY_MENU) for option_id in PARTY_MENU
    ]
    summary, events, _ = _run(_ScriptedPerceiver(cycle), max_steps=80)

    assert summary.status is RunStatus.ESCALATED
    stuck = _stuck(events)
    assert stuck.details["reason"] == "menu_limit:24"
    # The evidence names the bound that ran out, not the field counter.
    assert stuck.details["exhausted_decisions"] == 24
    assert stuck.details["menu_decisions_since_progress"] == 24
    assert stuck.details["decisions_since_progress"] == 0
    # Same recovery class as a field grind: distinct bound, identical recovery path.
    assert stuck.details["recovery_reason"] == "decision_limit"


def test_unverified_menu_input_still_spends_and_exhausts_the_menu_budget():
    """An input the run cannot verify is still a decision the menu budget has to carry."""
    cycle = [
        ("party.list", option_id, "field.menu", (0, 0), PARTY_MENU) for option_id in PARTY_MENU
    ]
    summary, events, _ = _run(
        _ScriptedPerceiver(cycle),
        max_steps=80,
        unverified_ids={f"party:slot{n}" for n in range(1, 6)},
    )

    assert summary.status is RunStatus.ESCALATED
    assert _stuck(events).details["reason"] == "menu_limit:24"


def test_repeating_open_cancel_cycle_is_still_bounded():
    """A genuine open/cancel cycle must stop, on evidence that names the real observation."""
    cycle = [
        ("menu.start", "open_start", "field.menu", (0, 0), START_MENU),
        ("menu.start", "start:exit", "field.menu", (0, 0), START_MENU),
    ]
    summary, events, _ = _run(_ScriptedPerceiver(cycle), max_steps=120)

    assert summary.status is RunStatus.ESCALATED
    stuck = _stuck(events)
    # The same (scene, option, fingerprint) hit the ineffective-attempt limit first: the
    # per-option guard catches a closed cycle before the menu budget is exhausted.
    assert stuck.details["option_id"] in {"open_start", "start:exit"}
    assert stuck.details["recovery_reason"] == "no_effect_action"
    assert not [
        event
        for event in events.of_type(EventType.PROGRESS_STUCK)
        if str(event.details.get("reason", "")).startswith("menu_limit:")
    ]


def test_field_scene_grind_still_stops_at_the_field_limit():
    cycle = [
        ("field.free", option_id, "field.step", (0, 0), FIELD_MENU) for option_id in FIELD_MENU
    ]
    summary, events, _ = _run(_ScriptedPerceiver(cycle), max_steps=40)

    assert summary.status is RunStatus.ESCALATED
    stuck = _stuck(events)
    assert stuck.details["reason"] == "decision_limit:8"
    assert stuck.details["exhausted_decisions"] == 8
    assert stuck.details["decisions_since_progress"] == 8
    assert stuck.details["menu_decisions_since_progress"] == 0


# -- verified field work must not launder a menu cycle ---------------------------------------


def test_verified_field_work_does_not_reset_the_menu_budget():
    """A cast proves field work, never menu work: it must not launder a repeating menu."""
    body = [
        ("party.list", option_id, "field.menu", (0, 0), PARTY_MENU) for option_id in PARTY_MENU[:5]
    ]
    script = []
    for _ in range(8):
        script.extend(body)
        script.append(("field.free", "cast:rod", "field.fish", (0, 0)))

    summary, events, _ = _run(_ScriptedPerceiver(script), max_steps=120)

    # Before the fix the cast cleared BOTH counters, so this run only stopped once one option
    # had been applied eight times (``no_effect_action``, after 40 menu decisions).  Keeping
    # the menu budget on verified field work makes the menu bound the one that fires.
    assert summary.status is RunStatus.ESCALATED
    stuck = _stuck(events)
    assert stuck.details["reason"] == "menu_limit:24"
    assert stuck.details["exhausted_decisions"] == 24
    assert stuck.details["decisions_since_progress"] == 0
