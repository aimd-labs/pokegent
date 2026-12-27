"""Item use in the field accepts the plain evolution announcement text (#1021).

A stone use prints "What? SHELLDER is evolving!" as a ``dialog.printing`` window before the
evolution scene; the boundary guard interrupted the whole macro there even though the
evolution committed (live-1143, pokedex 117 -> 118).  Fishing keeps the stricter set.
"""

from pokegent.actions.field.macros import executor_specs


def _specs():
    return {spec.ref: spec for spec in executor_specs()}


def test_item_use_specs_allow_the_plain_dialog_text_scene():
    specs = _specs()
    for ref in ("field.use_item", "item.use"):
        assert "dialog.printing" in specs[ref].allowed_scenes
        assert "dialog.advance" in specs[ref].allowed_scenes


def test_fishing_keeps_its_strict_boundary():
    assert "dialog.printing" not in _specs()["field.fish"].allowed_scenes
