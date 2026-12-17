"""Empirical RED primer: after a wild battle interrupts the Ruin Valley cut-door approach,
the engine must re-offer the cut-door approach once the battle settles back to ``field.free``.

Symptom (live-0689..0700, incident bundle 20261210T180121): the child repeatedly started
``cut_door:3:61`` (walk-up / Use Cut on the braille door) and every attempt was cut off by
E_INTERRUPTED_SCENE from a wild battle on Ruin Valley; the Cut was never landed and the Dotted
Hole entrance stayed unreachable.  The premise to verify (STEP X) is whether the option-builder
ALREADY re-arms / re-offers the cut-door approach after the interrupt settles.

This test drives the real FieldBuilder + BuilderRegistry through ``record_action_result`` exactly
as the live runner does: build a Ruin Valley frame where ``cut_door:3:61`` is chooseable, feed it
an INTERRUPTED (battle.message) ActionResult, then build again on the identical post-battle
field.free snapshot and assert the cut-door approach is still offered/chooseable.

Only invented map data (the shared test_ruin_valley_cut_door fixture): no ROM layout, save,
capture or generated game data is read.
"""

from test_ruin_valley_cut_door import _snapshot

from pokegent.actions._exec.models import ActionResult, ActionStatus
from pokegent.actions._exec.registry import VerifierRegistry
from pokegent.actions.field.builder import FieldBuilder
from pokegent.actions.field.verify import verifier_specs
from pokegent.errors import ErrorCode
from pokegent.options.registry import BuildContext, BuilderRegistry
from pokegent.state.scenes import SceneResult

CUT_DOOR = "cut_door:3:61"
FIELD_FREE = SceneResult(scene_id="field.free", confidence=1)


def _build(builders, snap):
    return builders.build(
        BuildContext(snapshot=snap, scene=FIELD_FREE),
        "d-synthetic-battle-interrupt",
    )


def _builder():
    builders = BuilderRegistry()
    builders.register_family("field", FieldBuilder(field_menu=False))
    verifiers = VerifierRegistry()
    for spec in verifier_specs():
        verifiers.register(spec)
    builders.bind_verifiers(verifiers)
    return builders


def test_cut_door_approach_reappears_after_battle_interrupt_settles():
    builders = _builder()

    closed = _snapshot()  # door closed, Cut carrier + Cascade badge present, tile reachable
    frame = _build(builders, closed)
    cut = frame.get(CUT_DOOR)
    assert cut is not None and cut.chooseable, (
        "precondition: the closed-door Ruin Valley frame offers the cut-door approach"
    )
    assert "battle_interrupted_retry" not in cut.facts

    # # A wild battle cuts off the approach mid-walk; control returns to field.free below.
    # # (Same loop as live: the option is not re-chosen during battle; the field frame returns.)
    builder = builders.for_scene("field.free")
    # The live symptom was cut off repeatedly (live-0700: 3 consecutive E_INTERRUPTED_SCENE).
    # Interrupts are not typed failures and the option is rebuilt fresh each field.free frame,
    # so even after several battle handoffs the approach must keep being re-offered.
    builder.record_action_result(
        closed, frame, CUT_DOOR,
        ActionResult(
            status=ActionStatus.INTERRUPTED,
            error_code=ErrorCode.E_INTERRUPTED_SCENE,
            interrupted_scene="battle.message",
        ),
        window=64,
    )

    post = _build(builders, closed)
    again = post.get(CUT_DOOR)
    assert again is not None and again.chooseable, (
        "the cut-door approach must be re-offered after the battle interrupt settles, "
        "not dropped from the served frontier (RED if absent)"
    )

    for _ in range(3):
        builder.record_action_result(
            closed, post, CUT_DOOR,
            ActionResult(
                status=ActionStatus.INTERRUPTED,
                error_code=ErrorCode.E_INTERRUPTED_SCENE,
                interrupted_scene="battle.message",
            ),
            window=64,
        )
        post = _build(builders, closed)
        still = post.get(CUT_DOOR)
        assert still is not None and still.chooseable, (
            "repeated battle-interrupts must not retire the cut-door approach "
            "(live-0700 E_INTERRUPTED_SCENE x3)"
        )
