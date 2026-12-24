"""Registration for the START/party family."""

from __future__ import annotations

from dataclasses import dataclass

from pokegent.actions._exec.registry import ExecutorRegistry, VerifierRegistry, VerifierSpec
from pokegent.actions._exec.verify import verifier_spec
from pokegent.actions.items import ItemCatalog, ItemOptionBuilder
from pokegent.actions.menu.start_party import refs as R
from pokegent.actions.menu.start_party.builder import StartPartyBuilder, decode_owned_menu
from pokegent.actions.menu.start_party.detect import StartPartyDetector, build_detectors
from pokegent.actions.menu.start_party.facts import _tables_from_env
from pokegent.actions.menu.start_party.macros import executor_specs
from pokegent.options.registry import BuilderRegistry
from pokegent.state.scenes import DetectorRegistry


@dataclass(frozen=True)
class StartPartyFamily:
    builder: StartPartyBuilder
    claimed_scenes: frozenset[str]


def register(
    *,
    detectors: DetectorRegistry,
    builders: BuilderRegistry,
    executors: ExecutorRegistry,
    verifiers: VerifierRegistry,
    config=None,
) -> StartPartyFamily:
    open_mode = bool((config or {}).get("open"))
    builders.bind_verifiers(verifiers)
    tables = _tables_from_env()
    builder = StartPartyBuilder(
        ItemOptionBuilder(ItemCatalog(tables)) if tables is not None else None
    )
    for detector in build_detectors(open_mode):
        detectors.register(detector)
    builders.register_scenes(sorted(R.CLAIMED_SCENES), builder)
    for spec in executor_specs():
        executors.register(spec)
    generic = verifier_spec(decode_owned_menu)

    def expected(v):
        if open_mode and v.frame.scene_id == R.START:
            # Every entry leads to a screen with an owner. On the way the picture is black, and
            # SAVE asks its question over a menu that stays drawn.
            return v.scene.scene_id not in (R.START, "scene.unknown")
        if open_mode and v.frame.scene_id == R.PARTY_LIST:
            # The item chosen before asks on (which move?), or its message is there already.
            phase = (v.scene.evidence or {}).get("phase")
            if phase in R.ASKING or v.scene.scene_id == "dialog.advance":
                return True
        return generic.predicate(v)

    verifiers.register(
        VerifierSpec(
            R.POST_EXPECTED,
            expected,
            max_frames=360,
            max_wall_s=20.0,
        )
    )
    detect = StartPartyDetector(open_mode).detect

    def question(snapshot):
        if (found := detect(snapshot)) is None:
            return None
        page = [p.current_char_ptr for p in snapshot.ui.text.printers if p.waiting_for_button]
        return found.scene_id, found.evidence["phase"], page

    def moved_on(v):  # to a screen with an owner, not into the black between two
        return v.scene.scene_id != "scene.unknown" and question(v.before) != question(v.after)

    verifiers.register(VerifierSpec(R.POST_MOVED_ON, moved_on, max_frames=360, max_wall_s=20.0))
    return StartPartyFamily(builder, R.CLAIMED_SCENES)
