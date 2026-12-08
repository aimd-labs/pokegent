"""Regression for aimd-labs/pokegent #624: 'Ruin Valley: failed Strength pushes stay legal
and loop for an hour while the boulder plan is unsolvable'.

Two defects, both pinned with synthetic state (no ROM):

1. A field obstacle option (``strength:<N>``) that fails TWICE with the SAME error code on an
   UNCHANGED state fingerprint must become ``UNAVAILABLE`` with ``reason=repeated_failure``,
   so the decider stops choosing it.  Today the ``_option`` builder only tags such options with
   ``selection_reason=repeated_failure`` while keeping them ``LEGAL``/chooseable forever.

2. When a map's ``boulder_plan`` is unsolvable and its Strength boulders are displaced from
   their start tile (Gen 3 resets displaced boulders on map reload), the builder must offer ONE
   typed recovery option that reloads the map (leave via the nearest exit, then return) instead
   of only an ``UNAVAILABLE`` diagnostic.
"""
from test_boulder_plan_cache_geometry import SWITCH
from test_summit_strength_boulder import _armed_snapshot

from pokegent.actions.field.boulder_options import boulder_options
from pokegent.actions.field.boulders import Goal, NoPlan
from pokegent.actions.field.builder import FieldBuilder
from pokegent.options.models import Legality, Option
from pokegent.options.registry import BuildContext
from pokegent.state.scenes import SceneResult


def _ctx(snap, recent_failed=()):
    return BuildContext(
        snapshot=snap,
        scene=SceneResult(scene_id="field.free", confidence=1),
        recent_failed=recent_failed,
    )


def _failure(option_id, error_code, fingerprint):
    return {
        "option_id": option_id,
        "scene_id": "field.free",
        "state_fingerprint": fingerprint,
        "status": "failed",
        "error_code": error_code,
        "progressed": False,
        "interrupted_scene": None,
        "failure_reason": None,
    }


def test_repeated_identical_failure_demotes_strength_to_unavailable():
    """Two failures of the same strength push with the SAME error code on the SAME fingerprint
    must drop the option out of the legal set, not leave it chooseable forever (#624)."""
    snap = _armed_snapshot()
    builder = FieldBuilder(field_menu=False)
    baseline = builder.build(_ctx(snap)).options
    push = [o for o in baseline if o.id == "strength:1"]
    assert push and push[0].legality is Legality.LEGAL

    ctx = _ctx(
        snap,
        recent_failed=(
            _failure("strength:1", "E_POSTCONDITION_NOT_MET", "fp-same"),
            _failure("strength:1", "E_POSTCONDITION_NOT_MET", "fp-same"),
        ),
    )
    demoted = [o for o in builder.build(ctx).options if o.id == "strength:1"]
    assert demoted, "strength:1 must still be surfaced (as a diagnostic), not dropped"
    option = demoted[0]
    assert not option.chooseable, "a twice-failed identical strength push must not be chooseable"
    assert option.legality in (Legality.UNAVAILABLE, Legality.UNSUPPORTED), option.legality
    assert option.facts.get("reason") == "repeated_failure", option.facts.get("reason")


def test_unsolvable_plan_on_displaced_boulders_offers_reload_recovery(monkeypatch):
    """When the boulder plan is unsolvable and the boulders are displaced from start, the builder
    offers one typed recovery option to reload the map, not only an UNAVAILABLE diagnostic."""
    from types import SimpleNamespace

    import pokegent.actions.field.boulder_options as bo

    snap = _armed_snapshot()
    state = snap.map

    class _DisplacedBoulder:
        local_id = 1
        xy = (5, 10)
        template_xy = (4, 10)  # displaced: xy != template_xy
        elevation = 3
        spawned = True
        hidden = False
        hide_flag = None
        reveal_flag = None

        @property
        def displaced(self):
            return self.xy != self.template_xy

    monkeypatch.setattr(bo, "boulders", lambda st: (_DisplacedBoulder(),))

    results = {Goal("switch", SWITCH): NoPlan(goal=Goal("switch", SWITCH), reason="unsolvable")}
    plans = SimpleNamespace(
        plans=lambda st, w, e: results,
        world=lambda st: object(),
    )
    # A nearest exit the recovery reuses (the real field frame always carries these).
    exit_option = Option(
        id="warp:91:7:0", label="Leave the cave", legality=Legality.LEGAL,
        facts={"target": {"kind": "warp", "x": 2, "y": 10, "index": 0}},
        executor_ref="field.warp", executor_args={"index": 0},
    )
    options = boulder_options(
        plans, snapshot=snap, state=state, options=[exit_option], objective=None, graph=None
    )
    recovery = [o for o in options if o.id.endswith(":reload")]
    assert recovery, "an unsolvable+displaced boulder plan must offer a reload recovery option"
    option = recovery[0]
    assert option.chooseable or option.legality in (Legality.LEGAL, Legality.CONDITIONAL)
    facts = option.facts
    assert "reload" in str(facts.get("recovery", "")).lower() or "reload" in option.label.lower()
