"""Shared synthetic second-title fixture for the plugin acceptance rows (#390).

One invented game title, one exact synthetic ROM digest, no ROM file, no real title and no
support claim. The fixture exists so more than one test can exercise the same second title
through the generic registry and observation seams without re-inventing the identity. Its
``compose`` returns the plugin-owned source/detector/builder/projection objects that the shared
pipeline and SDK actually consume; the fixture is still synthetic and adds no native title.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass

import pokegent.games.observation as observation
import pokegent.games.plugin as plugin
from pokegent.options.models import Legality, Option, fingerprint
from pokegent.options.registry import BuildContext, BuilderRegistry, FrameDraft
from pokegent.state.scenes import DetectorRegistry, PriorityClass, SceneResult

GAME = "crystal-next"
PROFILE_ID = "us-rev0"
CAPABILITIES = frozenset({"snapshot_source", "tournament_tree"})
ROM = b"synthetic-second-title-fixture" * 8
SCENE_ID = "field.free"


def rom_sha1() -> str:
    return hashlib.sha1(ROM).hexdigest()


# -- plugin-owned second-title pieces (no FireRed reader type is used for them) -------------------


class SecondTitleSnapshot:
    """A game-owned snapshot type: never a FireRed ``StateSnapshot`` instance.

    It carries exactly the generic attributes the shared pipeline reads (``usable``, ``bag``,
    ``snapshot_seq``). Touching a FireRed-only attribute such as ``health`` is a failure: that
    would mean the core grew a hidden title branch.
    """

    snapshot_seq: int
    restore_epoch: int = 0
    run_id: str = "second-title"
    usable: bool = True
    bag: tuple = ()

    def __init__(self, snapshot_seq: int) -> None:
        object.__setattr__(self, "snapshot_seq", snapshot_seq)

    def __getattr__(self, name):
        raise AssertionError(
            f"the shared core read the FireRed-specific attribute {name!r} of a "
            "second-title snapshot: a title branch leaked into the generic pipeline"
        )


class SecondTitleSource:
    """Yields one pre-authored synthetic snapshot per read; never advances a frame."""

    def __init__(self, *snapshots: SecondTitleSnapshot) -> None:
        self._snapshots = list(snapshots) or [SecondTitleSnapshot(1)]
        self.reads = 0
        self.inputs = 0

    def read_snapshot(self) -> SecondTitleSnapshot:
        self.reads += 1
        return self._snapshots[min(self.reads - 1, len(self._snapshots) - 1)]

    def press(self) -> None:  # pragma: no cover - the pipeline never writes input
        self.inputs += 1


class SecondTitleDetector:
    """Game-owned detector: claims its own scene from its own snapshot type."""

    name = "second_title_field"
    priority = PriorityClass.FIELD
    specificity = 0

    def detect(self, snapshot: SecondTitleSnapshot) -> SceneResult | None:
        if not isinstance(snapshot, SecondTitleSnapshot):
            return None
        return SceneResult(scene_id=SCENE_ID, confidence=1.0, detector=self.name)


class SecondTitleBuilder:
    """Game-owned builder: offers exactly one legal synthetic option."""

    def build(self, ctx: BuildContext) -> FrameDraft:
        return FrameDraft(
            options=(
                Option(
                    id="wait",
                    label="Wait",
                    legality=Legality.LEGAL,
                    executor_ref="second_title.wait",
                ),
            ),
            state_fingerprint=fingerprint(ctx.scene.scene_id),
        )


class SecondTitleProjection:
    """Game-owned observation factory bound to the admitted descriptor identity."""

    def __init__(self, descriptor: plugin.GamePluginDescriptor) -> None:
        self._descriptor = descriptor

    def __call__(self, snapshot: SecondTitleSnapshot):
        return make_observation(
            snapshot.snapshot_seq, SCENE_ID, descriptor=self._descriptor
        )


@dataclass(frozen=True, slots=True)
class SecondTitleServices:
    """The exact synthetic services composed after admission, not test-local replacements."""

    descriptor: plugin.GamePluginDescriptor
    source: SecondTitleSource
    detectors: DetectorRegistry
    builders: BuilderRegistry
    projection: SecondTitleProjection
    scene_id: str = SCENE_ID


class SecondTitlePlugin:
    """A reviewed fake second game; one exact synthetic ROM digest gates admission."""

    def __init__(self, *, snapshots: tuple[SecondTitleSnapshot, ...] | None = None) -> None:
        self.compose_calls = 0
        self._snapshots = (SecondTitleSnapshot(1),) if snapshots is None else tuple(snapshots)
        self.descriptor = plugin.GamePluginDescriptor(
            plugin_id=f"{GAME}:{PROFILE_ID}",
            game=GAME,
            profile_id=PROFILE_ID,
            contract_version=1,
            rom_sha1=rom_sha1(),
            capabilities=CAPABILITIES,
        )

    def compose(self) -> SecondTitleServices:
        self.compose_calls += 1
        builders = BuilderRegistry()
        builders.register_scenes((SCENE_ID,), SecondTitleBuilder())
        return SecondTitleServices(
            descriptor=self.descriptor,
            source=SecondTitleSource(*self._snapshots),
            detectors=DetectorRegistry([SecondTitleDetector()]),
            builders=builders,
            projection=SecondTitleProjection(self.descriptor),
        )


def make_observation(
    snapshot_seq: int,
    scene: str,
    *,
    descriptor: plugin.GamePluginDescriptor | None = None,
):
    """Build a valid generic observation envelope record for the fixture title."""
    game_id = GAME if descriptor is None else descriptor.game
    profile_id = PROFILE_ID if descriptor is None else descriptor.profile_id
    return observation.create_observation(
        enabled=True,
        game_id=game_id,
        profile_id=profile_id,
        snapshot_seq=snapshot_seq,
        restore_epoch=0,
        usable=True,
        payload={"scene": scene},
    )
