"""A family of detectors judges one immutable snapshot once, and a new one afresh."""

import pytest

from pokegent.actions.menu.dialog import detect as dialog
from pokegent.actions.menu.system_flow import detect as system_flow
from pokegent.state.scenes import OncePerSnapshot


@pytest.mark.parametrize("family", [dialog, system_flow])
def test_family_classifies_a_snapshot_once(monkeypatch, family):
    calls = []
    monkeypatch.setattr(family.E, "classify", lambda snapshot, extra: calls.append(snapshot))
    first, second = object(), object()
    detectors = family.build_detectors()
    calls.clear()
    for snapshot in (first, second):
        assert not any(detector.detect(snapshot) for detector in detectors)
    assert calls == [first, second]


def test_other_text_or_an_error_is_judged_again():
    answers = iter([ValueError(), 1, 2])

    def judge(snapshot, extra):
        answer = next(answers)
        if isinstance(answer, Exception):
            raise answer
        return answer

    once = OncePerSnapshot(judge)
    snapshot = object()
    with pytest.raises(ValueError):
        once(snapshot)
    assert once(snapshot) == once(snapshot) == 1
    assert once(snapshot, "text") == 2
