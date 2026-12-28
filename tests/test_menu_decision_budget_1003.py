"""Field-menu decisions have their own no-progress budget (issue #1003)."""

from pokegent.recovery import ProgressMonitor


def test_menu_decisions_do_not_spend_the_field_decision_budget():
    monitor = ProgressMonitor(8, now=0.0)

    for _ in range(15):
        monitor.note_decision(verified=False, option_id="party:cancel", menu=True)

    assert monitor.decisions_since_progress == 0
    assert monitor.menu_decisions_since_progress == 15
    assert monitor.due_reason() is None


def test_menu_decisions_are_still_bounded():
    monitor = ProgressMonitor(8, now=0.0)

    for _ in range(16):
        monitor.note_decision(verified=False, option_id="party:cancel", menu=True)

    assert monitor.due_reason() == "menu_decision_limit:16"


def test_field_decisions_keep_the_original_budget():
    monitor = ProgressMonitor(8, now=0.0)

    for _ in range(8):
        monitor.note_decision(verified=True, option_id="move:3")

    assert monitor.due_reason() == "decision_limit:8"


def test_progress_resets_both_budgets():
    monitor = ProgressMonitor(8, now=0.0)
    for _ in range(5):
        monitor.note_decision(verified=False, option_id="party:cancel", menu=True)
    for _ in range(3):
        monitor.note_decision(verified=True, option_id="move:3")

    monitor.reset_window(now=1.0, iteration=2)

    assert monitor.decisions_since_progress == 0
    assert monitor.menu_decisions_since_progress == 0
    assert monitor.due_reason() is None
