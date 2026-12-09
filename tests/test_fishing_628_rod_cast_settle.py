"""RED regression: a rod-cast result box must be dismissed with A, then settle as battle or field.

Live SixIsland_WaterPath / Route 25 symptom (#628 / #614): a Good Rod cast times out
every time with 'fishing attempt neither entered battle nor returned to a settled
field', on a map whose wild table is fishing-only. Repeat casts never produce a bite
encounter NOR a settled field.

Root cause (from pret/pokefirered `src/field_player_avatar.c` Task_Fishing and
`src/strings.c:1059-1061`): ALL three result strings -- "A POKeMON's on the hook!",
"Not even a nibble..", "It got away.." -- carry {PAUSE_UNTIL_PRESS}.  The bite path
(Fishing10/Fishing11) prints the box and gates FishingWildEncounter on
`!IsTextPrinterActive(0)`; the no-bite path (Fishing12/Fishing13/Fishing16) prints the
box and gates the avatar release on `!IsTextPrinterActive(0)`.  In BOTH cases the
avatar is still held (prevent_step True) while the box is up, and the game only
reaches its real terminal (battle OR settled field) AFTER the box is dismissed with A.

The current executor `fishing.drive` yields NO input after the cast, and
`_fishing_result_dialog` only accepts the box when `prevent_step` is already False.
Since prevent_step stays True until the box is dismissed, neither condition is ever
met -> the cast deadlocks and times out.  PR #625's fix (treat the box as a no-battle
terminal regardless of prevent_step) was rejected because it would drop the BITE box
("A POKeMON's on the hook!") as a settled no-battle, stranding the upcoming map -- PR
#625/issue #614 cloud says a bite path must NOT be dropped to 'settled field'.

Correct model: dismiss the PAUSE_UNTIL_PRESS result box with A, then let the real
terminal decide -- battle (bite) XOR settled free field (no-bite).  Never classify the
box itself as no_battle.
"""

from types import SimpleNamespace

from pokegent.actions._exec.models import Tap, WaitUntil
from pokegent.actions.field import fishing


def _box(scene: str, *, frame: int, waiting: bool, prevent_step: bool = True):
    """A post-cast result box on screen. By default the avatar is still held
    (prevent_step True), which is the Gen 3 Task_Fishing reality for every result
    message up to the moment it is dismissed."""
    ui = SimpleNamespace(
        valid=True,
        main=SimpleNamespace(in_battle=scene.startswith("battle.")),
        field=SimpleNamespace(valid=True, prevent_step=prevent_step, fade_active=False),
        text=SimpleNamespace(valid=True, any_active=True, waiting_for_button=waiting),
        script=SimpleNamespace(valid=True, controls_locked=True),
    )
    return SimpleNamespace(
        scene=SimpleNamespace(scene_id=scene, busy=False),
        snapshot=SimpleNamespace(ui=ui, emulator_frame=frame),
    )


def _free(frame: int):
    """A settled free field observation."""
    ui = SimpleNamespace(
        valid=True,
        main=SimpleNamespace(in_battle=False),
        field=SimpleNamespace(valid=True, prevent_step=False, fade_active=False),
        text=SimpleNamespace(valid=True, any_active=False, waiting_for_button=False),
        script=SimpleNamespace(valid=True, controls_locked=False),
    )
    return SimpleNamespace(
        scene=SimpleNamespace(scene_id="field.free", busy=False),
        snapshot=SimpleNamespace(ui=ui, emulator_frame=frame),
    )


def _battle(frame: int):
    ui = SimpleNamespace(
        valid=True,
        main=SimpleNamespace(in_battle=True),
        field=SimpleNamespace(valid=True, prevent_step=False, fade_active=False),
        text=SimpleNamespace(valid=True, any_active=False, waiting_for_button=False),
        script=SimpleNamespace(valid=True, controls_locked=False),
    )
    return SimpleNamespace(
        scene=SimpleNamespace(scene_id="battle.entering", busy=False),
        snapshot=SimpleNamespace(ui=ui, emulator_frame=frame),
    )


def _run_drive(obs_seq):
    """Drive the generator over an observation sequence, capturing the yielded steps.

    The caller feeds one observation per generator yield; a Tap/Advance step is echoed
    back with the same observation (no re-observe), matching the executor contract.
    Returns (steps, StopIteration value or None).
    """
    gen = fishing.drive(_free(0))
    steps = []
    value = None
    obs_iter = iter([_free(0)] + obs_seq)
    try:
        step = next(gen)
        # First step: wait for the cast.
        assert isinstance(step, WaitUntil)
        steps.append(step)
        obs = next(obs_iter)
        while True:
            step = gen.send(obs)
            if isinstance(step, Tap):
                steps.append(step)
                # Tap is echoed back with the same observation (no re-observe).
                obs = next(obs_iter)
                continue
            if isinstance(step, WaitUntil):
                steps.append(step)
                obs = next(obs_iter)
                continue
            raise RuntimeError(f"unexpected step {step!r}")
    except StopIteration as stop:
        value = stop.value
    except StopIteration:
        pass
    return steps, value


def test_cast_result_box_must_be_dismissed_with_a_tap():
    """RED: a post-cast result box (prevent_step still held) must yield a Tap(A) to
    dismiss the PAUSE_UNTIL_PRESS box -- the current drive yields only WaitUntil and
    deadlocks to a timeout."""
    steps, _ = _run_drive([_box("dialog.advance", frame=200, waiting=True)])
    # RED: the executor must send input to dismiss the result box.
    assert any(isinstance(step, Tap) for step in steps), (
        "a fishing result box must be dismissed with an A tap, not waited on forever"
    )


def test_bite_box_dismiss_then_battle_resolves_as_battle():
    """RED: dismissing the 'on the hook' bite box lets FishingWildEncounter start the
    battle; the outcome must be 'battle', never a settled no-battle."""
    obs_seq = [
        _box("dialog.advance", frame=200, waiting=True),
        _box("dialog.advance", frame=220, waiting=True),  # echoed back after Tap
        _battle(frame=240),
    ]
    steps, value = _run_drive(obs_seq)
    assert any(isinstance(step, Tap) for step in steps)
    assert value == "battle"


def test_no_bite_box_dismiss_then_field_settles_as_no_battle():
    """RED: dismissing the 'not even a nibble' box releases the avatar; a settled free
    field then resolves as no_battle."""
    obs_seq = [
        _box("dialog.advance", frame=200, waiting=True),
        _box("dialog.advance", frame=220, waiting=True),  # echoed back after Tap
        _free(frame=240),
        _free(frame=240 + fishing.FREE_SETTLE_FRAMES),
    ]
    steps, value = _run_drive(obs_seq)
    assert any(isinstance(step, Tap) for step in steps)
    assert value == "no_battle"


def test_mid_reel_dots_box_is_not_dismissed():
    """GREEN companion: the mid-reel 'dots' box is a printing dialog (waiting_for_button
    False); it must NOT be treated as a result box to dismiss -- pressing A there would
    corrupt the reeling task."""
    steps, _ = _run_drive([_box("dialog.printing", frame=120, waiting=False)])
    assert not any(isinstance(step, Tap) for step in steps)
