"""A script parked in ``waitstate`` with the controls released does not hold the field.

The scene said ``field.free`` for that state and the field controls said "script": the agent was
offered people and doors but no step, and every field action that waits for a free field at its end
failed, as long as the script stayed parked (live-0752, Sevault Canyon). Synthetic RAM only.
"""

from test_field_start_menu_entry import _snap, _ui

from pokegent.actions.field import controls
from pokegent.state.scenes import SceneResult

FREE = SceneResult(scene_id="field.free", confidence=1, detector="synthetic")


def _parked_ui(**script):
    ui = _ui()
    base = {
        "valid": True,
        "confidence": 1,
        "running": True,
        "status": 1,
        "status_name": "waiting",
        "mode": 1,
        "mode_name": "bytecode",
        "controls_locked": False,
        **script,
    }
    return ui.model_copy(update={"script": type(ui.script).model_validate(base)})


def _snap_with_script(**script):
    ui = _parked_ui(**script)
    field = type(ui.field).model_validate(
        {**ui.field.model_dump(), "forced_movement": False, "warp_pending": False}
    )
    return _snap(ui=ui.model_copy(update={"field": field}))


def test_parked_waiting_script_keeps_the_walk_controls():
    snap = _snap_with_script()
    assert controls.withheld_reason(snap, FREE) is None
    assert controls.controllable(snap, FREE) is True
    ids = [option.id for option in controls.control_options(snap, FREE)]
    assert "ctl:walk:E:1" in ids
    assert any(i.startswith("ctl:press:") for i in ids)


def test_locked_running_or_native_scripts_still_withhold_the_controls():
    assert controls.withheld_reason(_snap_with_script(controls_locked=True), FREE) is not None
    assert (
        controls.withheld_reason(_snap_with_script(status=2, status_name="running"), FREE)
        is not None
    )
    assert (
        controls.withheld_reason(_snap_with_script(mode=2, mode_name="native"), FREE) is not None
    )


def test_the_relaxation_is_the_stationary_waitstate_only():
    ui = _parked_ui()

    def with_field(**changes):
        return ui.model_copy(
            update={"field": type(ui.field).model_validate({**ui.field.model_dump(), **changes})}
        )

    assert controls.withheld_reason(_snap(ui=with_field(fade_active=True)), FREE) is not None
    assert controls.withheld_reason(_snap(ui=with_field(warp_pending=True)), FREE) is not None
