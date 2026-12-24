from types import SimpleNamespace

from pokegent.actions.field import macros
from pokegent.actions.field.macros import party_item_use_verified


def snapshot(*, hp: int, quantity: int, status: int = 0):
    mon = SimpleNamespace(slot=0, hp=hp, status=status, species=131)
    item = SimpleNamespace(item_id=20, quantity=quantity)
    pocket = SimpleNamespace(items=(item,))
    return SimpleNamespace(party=(mon,), bag=(pocket,))


def test_party_item_use_requires_effect_and_consumption():
    before = snapshot(hp=46, quantity=1)
    assert party_item_use_verified(before, snapshot(hp=260, quantity=0), 20, 0, "hp")
    assert not party_item_use_verified(before, snapshot(hp=46, quantity=0), 20, 0, "hp")
    assert not party_item_use_verified(before, snapshot(hp=260, quantity=1), 20, 0, "hp")


def test_party_item_use_verifies_status_effects():
    before = snapshot(hp=260, quantity=1)
    assert party_item_use_verified(before, snapshot(hp=260, quantity=0, status=1), 20, 0, "status")
    assert not party_item_use_verified(before, snapshot(hp=260, quantity=0), 20, 0, "status")


# -- one list deeper: the BERRY POUCH, and the move an ETHER is for -------------------------------


class Screen:
    """A list with a cursor, the way the macros see it."""

    def __init__(self, tasks, cb2="CB2_BagMenuRun", ptr=0, row=0):
        self.tasks, self.cb2, self.ptr, self.row = tasks, cb2, ptr, row

    def seen(self):
        menu = SimpleNamespace(cursor_pos=self.row, min_cursor_pos=0, max_cursor_pos=3,
                               window_in_use=True, consistent=True)  # fmt: skip
        listing = SimpleNamespace(window_in_use=True, scroll_offset=0, cursor_row=self.row)
        ui = SimpleNamespace(
            valid=True, field=SimpleNamespace(fade_active=False),
            main=SimpleNamespace(callback2=SimpleNamespace(name=self.cb2, ptr=self.ptr)),
            tasks=SimpleNamespace(active=[
                SimpleNamespace(func=SimpleNamespace(ptr=ptr | 1)) for ptr in self.tasks]),
            menu=SimpleNamespace(menu=menu, list_menu=listing))  # fmt: skip
        return SimpleNamespace(snapshot=SimpleNamespace(ui=ui))


def drive(steps, screen, on_a=lambda _screen: None):
    """Run a macro against the screen; the buttons it pressed."""
    pressed, answer = [], None
    while True:
        try:
            step = steps.send(answer)
        except StopIteration:
            return pressed
        if isinstance(step, macros.Tap):
            pressed.append(step.buttons)
            if step.buttons == "a":
                on_a(screen)
            else:
                screen.row += {"down": 1, "up": -1}[step.buttons]
        answer = screen.seen()
        if isinstance(step, macros.WaitUntil):
            assert step.predicate(answer)


def test_an_ether_goes_to_the_move_that_was_named():
    screen = Screen([macros.WHICH_MOVE_TASK])
    steps = macros.FieldMacros._select_move(None, screen.seen(), 2)
    assert drive(steps, screen) == ["down", "down", "a"] and screen.row == 2


def test_a_berry_is_taken_from_the_pouch_in_the_bag(monkeypatch):
    phases = {name: ptr for ptr, name in macros.POUCH_PHASES.items()}
    screen = Screen([phases["pouch_list"]], ptr=macros.CB2_BERRY_POUCH)
    opened = []

    def pouch(_cls, _ctx, obs, item_id, pocket, _index):
        opened.append((item_id, pocket))
        return obs
        yield

    monkeypatch.setattr(macros.FieldMacros, "_select_bag_item", classmethod(pouch))
    berries = SimpleNamespace(pocket="berries", items=[
        SimpleNamespace(item_id=number) for number in (133, 138, 139)])  # fmt: skip
    ctx = SimpleNamespace(snapshot=SimpleNamespace(bag=[berries]))
    presses = []

    def on_a(at):
        presses.append(at.row)
        if len(presses) == 2:  # the first A opens the pouch, the second the menu of the berry
            at.tasks = [phases["pouch_context"]]

    steps = macros.FieldMacros._select_berry(ctx, screen.seen(), 139)
    assert drive(steps, screen, on_a) == ["a", "down", "down", "a"]
    assert opened == [(macros.BERRY_POUCH_ITEM, "key_items")] and presses == [0, 2]


def test_the_pouch_is_read_only_while_it_is_open_and_not_fading():
    ready = Screen([next(iter(macros.POUCH_PHASES))], ptr=macros.CB2_BERRY_POUCH)
    assert macros._pouch_phase(ready.seen()) in macros.POUCH_PHASES.values()
    fading = ready.seen()
    fading.snapshot.ui.field.fade_active = True
    assert macros._pouch_phase(fading) is None
    assert macros._pouch_phase(Screen(ready.tasks).seen()) is None
