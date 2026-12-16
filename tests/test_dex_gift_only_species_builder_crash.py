"""Dex objective for a gift-only species (no target.map) must not crash the field builder.

live-0892/0893/0894 boot-crash (2026-12-16): the player set ``dex_goal`` rev 3694 for
Bulbasaur (<species 1>, gift-only on the single cart; the starter was Charmander so it is
NOT wild-catchable) with ``target.map: null``.  On every boot the field builder died at the
first frame build with ``AttributeError: 'PokemonGiftSource' object has no attribute 'kind'``
at ``builder.py:933`` — the ``claimable_collect_npcs`` genexpr assumes every collect source
has a ``kind``/``spawned_by``, but ``resolve_collect_navigation`` hands back
``PokemonGiftSource`` rows for gift-only species.  RED: the real ``FieldBuilder._free`` must
build a frame when ``collect_sources`` contains a ``PokemonGiftSource``; GREEN: it filters
those rows out of the claimable set instead of raising.
"""

from types import SimpleNamespace

from test_objective_budget_reuse import SearchGraph, _snapshot, _state

from pokegent.actions.field.builder import FieldBuilder
from pokegent.games.gen3.firered.maps.world import PokemonGiftSource
from pokegent.goals.models import Objective, Target
from pokegent.goals.validate import ResolvedObjective, ResolvedTarget
from pokegent.navigation.adapter import NavigationAdapter
from pokegent.options.registry import BuildContext
from pokegent.state.scenes import SceneResult


def _gift_source(map_key=(0, 0), object_id=7, status="used") -> PokemonGiftSource:
    return PokemonGiftSource(
        map_key=map_key,
        map_name="Gift Map",
        object_id=object_id,
        species=1,
        species_name="BULBASAUR",
        level=5,
        gift_flag=0x828,
        gate_flags=(),
        gate_unset_flags=(),
        gate_items=(),
        gate_money=None,
        gate_coins=None,
        gate_unknown=False,
        status=status,
    )


def _world(gift_source):
    return SimpleNamespace(
        wild_encounter_sources=lambda species: (),
        tables=SimpleNamespace(species_name=lambda species: "BULBASAUR"),
        pokemon_gift_sources=lambda snapshot, species, include_used=False: (gift_source,),
        view=lambda snapshot: SimpleNamespace(
            items=(),
            npcs=(),
            dex=SimpleNamespace(
                seen_count=0,
                caught_count=0,
                new_species=(),
                oak_next_count=None,
                oak_next_reward=None,
            ),
            marts=(),
            party_need=(),
            party_facts=(),
        ),
    )


def _resolved_dex() -> ResolvedObjective:
    return ResolvedObjective(
        Objective(
            objective_id="dex_goal",
            revision=1,
            kind="dex",
            target=Target(species=1),
        ),
        ResolvedTarget(species=1),
        (),
    )


def _builder(gift_source, resolved):
    state = _state()
    adapter = NavigationAdapter(SearchGraph(state))
    return (
        FieldBuilder(
            field_menu=False,
            objectives=lambda goal_id: resolved if goal_id == "dex_goal" else None,
            navigation=adapter,
            world=_world(gift_source),
        ),
        _snapshot(state),
    )


def test_dex_goal_for_gift_only_species_builds_a_frame() -> None:
    """The claimable-collect genexpr must survive a PokemonGiftSource in collect_sources."""
    resolved = _resolved_dex()
    builder, snap = _builder(_gift_source(), resolved)
    draft = builder.build(
        BuildContext(
            snapshot=snap,
            scene=SceneResult(
                scene_id="field.free", confidence=1, detector="synthetic_field"
            ),
            goal_id="dex_goal",
        )
    )
    assert draft.options is not None


def test_claimable_set_excludes_gift_sources_via_getattr() -> None:
    """A PokemonGiftSource (no ``kind``/``spawned_by``) is never a claimable NPC."""
    source = _gift_source()
    assert not hasattr(source, "kind")
    assert not hasattr(source, "spawned_by")



