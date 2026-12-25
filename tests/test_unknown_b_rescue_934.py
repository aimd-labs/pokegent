"""Unknown-screen B-rescue (issue #934).

Owner decision 2026-12-25 (Carlos): an unclassifiable screen may receive ONE B press when it
is provably low-risk, then re-detect; still unknown -> escalate exactly as before. Conditions:
only one B per incident, only after the image stayed unchanged (stability gate), never in
battle / evolution / saving / name entry; log with a screenshot; test success + every
exception. Directional taps and A are never offered on an unknown screen.

Synthetic RAM only: no ROM, no save.
"""

from types import SimpleNamespace

import pytest
from test_field_start_menu_entry import _snap

from pokegent.actions._exec.models import Advance, Tap, Terminal
from pokegent.actions.unknown import (
    UnknownBuilder,
    UnknownIncidentState,
    _b_press_is_risky,
    _tap_b_stable,
    main_callback,
)
from pokegent.games.gen3.firered.reader.ui_schemas import UiEvidence
from pokegent.options.registry import BuildContext
from pokegent.state.scenes import SceneResult

UNKNOWN_CALLBACK = 0x0819CA40  # a callback the profile does not know


def _unknown_ui() -> UiEvidence:
    section = {"valid": True, "confidence": 1}
    return UiEvidence.model_validate(
        {
            "valid": True,
            "callback_id": f"fn:0x{UNKNOWN_CALLBACK:08X}",
            "main": {
                **section,
                "callback2": {"ptr": UNKNOWN_CALLBACK, "name": None, "verified": False},
                "in_battle": False,
            },
            "tasks": {**section, "active": []},
            "text": section,
            "script": {**section, "running": False, "controls_locked": False},
            "menu": {**section},
            "field": {
                **section,
                "fade_active": False,
                "moving": False,
                "turning": False,
                "prevent_step": False,
                "forced_movement": False,
            },
        }
    )


def _ctx(snap, busy=False):
    return BuildContext(
        snapshot=snap,
        scene=SceneResult(scene_id="scene.unknown", confidence=0.9, detector="none", busy=busy),
        goal_id=None,
    )


def _draft(ui=None, busy=False, state=None):
    builder = UnknownBuilder(state=state)
    return builder.build(_ctx(_snap(ui=ui or _unknown_ui()), busy=busy))


def _nui(**overrides) -> SimpleNamespace:
    """Plain fake UI for the risky-gate unit tests (no pydantic coupling)."""
    section = {"valid": True, "confidence": 1}
    ui = SimpleNamespace(
        valid=True,
        main=SimpleNamespace(
            in_battle=False, callback2=SimpleNamespace(ptr=UNKNOWN_CALLBACK)
        ),
        tasks=SimpleNamespace(active=[]),
        script=SimpleNamespace(running=False, controls_locked=False),
        text=section,
        text_printer=None,
        controls_locked=None,  # field callbacks only, else None (matches UiEvidence)
        menu=SimpleNamespace(menu=SimpleNamespace(window_in_use=False)),
        field=SimpleNamespace(fade_active=False, moving=False, forced_movement=False),
    )
    for key, value in overrides.items():
        setattr(ui, key, value)
    return ui


def _nsnap(ui=None, battle=None, usable=True):
    ui = ui or _nui()
    return SimpleNamespace(ui=ui, battle=battle, usable=usable, model_dump=lambda: {})


# -- build(): the frame on a clean unknown screen --------------------------------------------


def test_clean_unknown_offers_wait_and_one_b_only():
    draft = _draft()
    ids = [option.id for option in draft.options]
    assert "wait:30" in ids
    assert "tap:b" in ids
    # B is the only recovery input: the B option is the stability-gated macro (no args by
    # construction -> presses B, never A or a D-pad key), and no option uses the raw tap.
    b = next(o for o in draft.options if o.id == "tap:b")
    assert b.executor_ref == "unknown.tap_stable"
    assert b.executor_args == {}
    assert b.postcondition_ref == "unknown.b_pressed"
    assert not [o for o in draft.options if o.executor_ref == "unknown.tap"]
    assert "screenshot" in draft.context.get("screen", "").lower()


# -- risky gates: every Carlos exception ------------------------------------------------


def test_b_withheld_during_battle():
    snap = _nsnap(battle={"active": True})
    assert _b_press_is_risky(snap, _ctx(snap)) is True


def test_b_withheld_while_text_is_printing():
    snap = _nsnap(_nui(text_printer="printing"))
    assert _b_press_is_risky(snap, _ctx(snap)) is True


def test_b_withheld_when_script_running():
    snap = _nsnap(_nui(script=SimpleNamespace(running=True, controls_locked=False)))
    assert _b_press_is_risky(snap, _ctx(snap)) is True


def test_b_withheld_when_controls_locked():
    snap = _nsnap(_nui(script=SimpleNamespace(running=True, controls_locked=True)))
    assert _b_press_is_risky(snap, _ctx(snap)) is True


def test_b_withheld_when_scene_busy():
    snap = _nsnap()
    assert _b_press_is_risky(snap, _ctx(snap, busy=True)) is True
    assert [o.id for o in _draft(busy=True).options] == ["wait:30"]


def test_b_withheld_when_menu_window_open():
    snap = _nsnap(_nui(menu=SimpleNamespace(menu=SimpleNamespace(window_in_use=True))))
    assert _b_press_is_risky(snap, _ctx(snap)) is True


def test_b_withheld_when_ui_invalid():
    snap = _nsnap(_nui(valid=False))
    assert _b_press_is_risky(snap, _ctx(snap)) is True
    invalid_ui = _unknown_ui().model_copy(update={"valid": False})
    assert [o.id for o in _draft(ui=invalid_ui).options] == ["wait:30"]


@pytest.mark.parametrize("section", ["text", "tasks", "script", "menu", "main", "battle"])
def test_b_withheld_when_a_ui_section_is_unreadable(section):
    # An unreadable section means *unknown*, never safe (owner review 2026-12-25)
    ui_data = _unknown_ui().model_dump(mode="json")
    if section == "battle":
        ui_data["battle"] = {"valid": False, "confidence": 0.0, "read_errors": []}
    else:
        ui_data[section]["valid"] = False
    ui = UiEvidence.model_validate(ui_data)
    snap = _snap(ui=ui)
    assert _b_press_is_risky(snap, _ctx(snap)) is True
    assert [o.id for o in _draft(ui=ui).options] == ["wait:30"]


@pytest.mark.parametrize("section", ["text", "tasks", "script", "menu", "main"])
def test_b_withheld_when_a_required_section_was_not_read(section):
    # A missing section means the reader could not read it: B may not go out (owner review:
    # "nur anbieten, wenn Text, Skript, Menü und Tasks wirklich gelesen wurden"). Real reader
    # data always carries every section (valid=False when unreadable), so this exercises the
    # defensive None branch through the plain fake.
    ui = _nui()
    delattr(ui, section)
    snap = _nsnap(ui=ui)
    assert _b_press_is_risky(snap, _ctx(snap)) is True


def test_b_withheld_during_name_entry():
    ui_data = _unknown_ui().model_dump(mode="json")
    ui_data["main"]["naming_kind"] = 1
    ui_data["main"]["naming_screen_state"] = 2
    ui = UiEvidence.model_validate(ui_data)
    snap = _snap(ui=ui)
    assert _b_press_is_risky(snap, _ctx(snap)) is True


def test_b_withheld_on_evolution_task_signature():
    ui_data = _unknown_ui().model_dump(mode="json")
    ui_data["task_signatures"] = ("Task_EvolutionScene",)
    ui = UiEvidence.model_validate(ui_data)
    snap = _snap(ui=ui)
    assert _b_press_is_risky(snap, _ctx(snap)) is True


def test_b_withheld_on_save_task_signature():
    ui_data = _unknown_ui().model_dump(mode="json")
    ui_data["task_signatures"] = ("Task_HandleSaveDialog",)
    ui = UiEvidence.model_validate(ui_data)
    snap = _snap(ui=ui)
    assert _b_press_is_risky(snap, _ctx(snap)) is True


def test_b_withheld_on_evolution_callback_label():
    ui_data = _unknown_ui().model_dump(mode="json")
    ui_data["main"]["callback2"] = {"ptr": 0x080CDD18, "name": "CB2_EvolutionSceneUpdate",
                                    "verified": True}
    ui = UiEvidence.model_validate(ui_data)
    snap = _snap(ui=ui)
    assert _b_press_is_risky(snap, _ctx(snap)) is True


def test_clean_unknown_is_not_risky():
    snap = _nsnap()
    assert _b_press_is_risky(snap, _ctx(snap)) is False


# -- one B per incident ------------------------------------------------------------------


def test_one_b_per_incident():
    state = UnknownIncidentState()
    assert [o.id for o in _draft(state=state).options] == ["wait:30", "tap:b"]
    state.mark(UNKNOWN_CALLBACK)
    # same callback: no second B, only observation -> the run escalates exactly as before
    assert [o.id for o in _draft(state=state).options] == ["wait:30"]
    # a different unknown callback is a new incident and may have its single B
    data = _unknown_ui().model_dump(mode="json")
    data["callback_id"] = "fn:0x0819CA41"
    data["main"]["callback2"]["ptr"] = 0x0819CA41
    other = UiEvidence.model_validate(data)
    assert "tap:b" in [o.id for o in _draft(ui=other, state=state).options]


# -- stable macro ----------------------------------------------------------------------


def test_macro_waits_then_taps_b_when_screen_stable():
    snap = _nsnap()
    state = UnknownIncidentState()
    gen = _tap_b_stable(SimpleNamespace(snapshot=snap, scene=_ctx(snap).scene), state)
    step1 = next(gen)
    assert isinstance(step1, Advance)
    # push back an observation with the SAME callback (unchanged screen for ~2 s)
    obs = SimpleNamespace(snapshot=_nsnap())
    step2 = gen.send(obs)
    assert isinstance(step2, Tap) and step2.buttons == "B"
    # the incident is marked BEFORE the press, so a tap that fails still prevents a
    # second B against the same screen
    assert state.already_tried(UNKNOWN_CALLBACK)
    with pytest.raises(StopIteration):
        gen.send(SimpleNamespace(snapshot=_nsnap()))
    assert state.already_tried(UNKNOWN_CALLBACK)


def test_macro_aborts_when_screen_changes_during_stability_wait():
    snap = _nsnap()
    state = UnknownIncidentState()
    gen = _tap_b_stable(SimpleNamespace(snapshot=snap, scene=_ctx(snap).scene), state)
    next(gen)
    changed = _nui()
    changed.main.callback2.ptr = 0x0819CA41
    obs = SimpleNamespace(snapshot=_nsnap(ui=changed))
    step2 = gen.send(obs)
    assert isinstance(step2, Terminal)
    assert "stability" in step2.reason
    assert not state.already_tried(UNKNOWN_CALLBACK)


def test_macro_aborts_when_ui_digest_changes_during_wait():
    snap = _nsnap()
    state = UnknownIncidentState()
    gen = _tap_b_stable(SimpleNamespace(snapshot=snap, scene=_ctx(snap).scene), state)
    next(gen)
    # Same callback, but the UI digest moved (dialog/animation appeared): the RAM-level
    # picture changed, so the blind B must not go out.
    changed = _nui()
    changed.scene_digest = lambda: "changed"
    step2 = gen.send(SimpleNamespace(snapshot=_nsnap(ui=changed)))
    assert isinstance(step2, Terminal)
    assert "stability" in step2.reason
    assert not state.already_tried(UNKNOWN_CALLBACK)


def test_macro_rechecks_locks_and_aborts_when_risky_after_wait():
    snap = _nsnap()
    state = UnknownIncidentState()
    gen = _tap_b_stable(SimpleNamespace(snapshot=snap, scene=_ctx(snap).scene), state)
    next(gen)
    # Nothing changed on the surface, but between the two reads a printer started: the
    # post-wait re-check must refuse the press and leave the incident untried so a later
    # clean frame can retry it.
    risky = _nui()
    risky.text_printer = object()
    step2 = gen.send(SimpleNamespace(snapshot=_nsnap(ui=risky)))
    assert isinstance(step2, Terminal)
    assert "risky" in step2.reason
    assert not state.already_tried(UNKNOWN_CALLBACK)


def test_main_callback_reads_ptr():
    assert main_callback(_nsnap()) == UNKNOWN_CALLBACK
