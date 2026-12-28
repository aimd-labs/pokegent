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


def test_mixed_field_and_menu_decisions_keep_separate_counters():
    """7 field + 15 menu decisions: neither budget tripped yet, the 16th menu decision trips."""
    monitor = ProgressMonitor(8, now=0.0)

    for _ in range(7):
        monitor.note_decision(verified=False, option_id="move:3")
    for _ in range(15):
        monitor.note_decision(verified=False, option_id="party:cancel", menu=True)

    assert monitor.decisions_since_progress == 7
    assert monitor.menu_decisions_since_progress == 15
    assert monitor.due_reason() is None

    monitor.note_decision(verified=False, option_id="party:cancel", menu=True)

    assert monitor.due_reason() == "menu_decision_limit:16"


def test_menu_errand_cancelled_and_reopened_shares_one_budget():
    """Four cancelled/reopened menu errands spend one menu budget, not four."""
    monitor = ProgressMonitor(8, now=0.0)
    errand = ["open_start", "start:pokemon", "party:cancel", "start:exit"]

    for _ in range(4):
        for option_id in errand:
            monitor.note_decision(verified=False, option_id=option_id, menu=True)

    assert monitor.due_reason() == "menu_decision_limit:16"


def test_verified_field_progress_resets_the_menu_budget():
    monitor = ProgressMonitor(8, now=0.0)
    for _ in range(12):
        monitor.note_decision(verified=False, option_id="party:cancel", menu=True)

    monitor.reset_window(now=1.0, iteration=2)

    assert monitor.menu_decisions_since_progress == 0
    assert monitor.due_reason() is None
