"""#178: a route edge that is not an exposed option must not trip the payload-leak guard."""

import pytest

from pokegent.options.models import (
    DecisionFrame,
    Legality,
    Option,
    PayloadLeakError,
    assert_payload_clean,
    fingerprint,
    to_system_one_payload,
)


def _option(option_id: str, **extra) -> Option:
    return Option(
        id=option_id,
        label="Travel to the connected map",
        description="Travel to the connected map.",
        legality=Legality.LEGAL,
        executor_ref="field.edge",
        executor_args={"edge": option_id, **extra},
        postcondition_ref="pc.edge",
    )


def _frame(
    route: list[str],
    options: tuple[Option, ...] | None = None,
    context: dict | None = None,
) -> DecisionFrame:
    if options is None:
        options = (_option("edge:E:3:25"), _option("edge:W:3:34"))
    return DecisionFrame(
        run_id="synthetic",
        decision_id="dec-178",
        snapshot_seq=1,
        scene_id="field.free",
        scene_confidence=1.0,
        state_fingerprint=fingerprint("field.free"),
        options=options,
        context=context if context is not None else {"navigation": {"route": route}},
    )


def test_route_edge_not_in_options_is_relabeled_not_leaked():
    frame = _frame(["walk east", "edge:E:3:6"])
    payload = to_system_one_payload(frame)
    assert_payload_clean(payload, frame)
    assert "edge:E:3:6" not in str(payload)
    assert set(payload["criteria"]) == {"edge:E:3:25", "edge:W:3:34"}


def test_route_edge_that_is_an_option_is_kept():
    frame = _frame(["edge:E:3:25"])
    assert to_system_one_payload(frame)["state"]["navigation"]["route"] == ["edge:E:3:25"]


def test_guard_still_rejects_unsanitized_edge_key():
    frame = _frame(["edge:E:3:6"])
    payload = to_system_one_payload(_frame(["walk east"]))
    payload["state"]["navigation"] = {"route": ["edge:E:3:6"]}
    with pytest.raises(PayloadLeakError):
        assert_payload_clean(payload, frame)


def test_route_warp_not_in_options_is_relabeled_not_leaked():
    frame = _frame(["walk east", "warp:3:6:1"])
    payload = to_system_one_payload(frame)
    assert_payload_clean(payload, frame)
    assert "warp:3:6:1" not in str(payload)
    assert set(payload["criteria"]) == {"edge:E:3:25", "edge:W:3:34"}


def test_route_warp_that_is_an_option_is_kept():
    frame = _frame(["warp:3:6:1"], options=(_option("warp:3:6:1"),))
    assert to_system_one_payload(frame)["state"]["navigation"]["route"] == ["warp:3:6:1"]


def test_genuine_executor_ref_leak_is_still_caught():
    frame = _frame(["walk east"])
    payload = to_system_one_payload(frame)
    payload["state"]["navigation"] = {"route": ["walk east", "field.edge"]}
    with pytest.raises(PayloadLeakError):
        assert_payload_clean(payload, frame)


def test_guard_still_rejects_unsanitized_warp_key():
    frame = _frame(["warp:3:6:1"])
    payload = to_system_one_payload(_frame(["walk east"]))
    payload["state"]["navigation"] = {"route": ["warp:3:6:1"]}
    with pytest.raises(PayloadLeakError):
        assert_payload_clean(payload, frame)


# -- the rest of the executor-key family (#run churn, edge:E:3:45 payload leak) ------------------


def test_route_cut_key_not_in_options_is_relabeled():
    frame = _frame(["walk east", "then use cut:9 on the tree"])
    payload = to_system_one_payload(frame)
    assert_payload_clean(payload, frame)
    assert "cut:9" not in str(payload)
    assert "the tree in front" in payload["state"]["navigation"]["route"][1]


def test_route_strength_smash_and_boulder_plan_keys_are_relabeled():
    frame = _frame(
        [
            "use strength:2 on the boulder",
            "use rock_smash:4 on the rock",
            "push boulder_plan:3:9:1 north",
            "use move:100:3:14:0:N",
        ]
    )
    payload = to_system_one_payload(frame)
    assert_payload_clean(payload, frame)
    rendered = " ".join(payload["state"]["navigation"]["route"])
    for token in ("strength:2", "rock_smash:4", "boulder_plan:3:9:1", "move:100:3:14:0:N"):
        assert token not in rendered
    assert "the boulder" in rendered
    assert "the breakable rock" in rendered
    assert "a forced step" in rendered


def test_executor_key_that_is_an_offered_option_is_kept():
    option = Option(
        id="cut:9",
        label="Cut the tree in front",
        description="Cut the tree in front.",
        legality=Legality.LEGAL,
        executor_ref="field.cut",
        executor_args={"tree": 9},
        postcondition_ref="pc.cut",
    )
    frame = _frame(["cut:9"], options=(option,))
    assert to_system_one_payload(frame)["state"]["navigation"]["route"] == ["cut:9"]


def test_mapping_key_with_edge_token_is_relabeled():
    frame = _frame(
        [],
        context={"navigation": {"by_edge": {"edge:E:3:45": "walk east"}}},
    )
    payload = to_system_one_payload(frame)
    assert_payload_clean(payload, frame)
    assert payload["state"]["navigation"]["by_edge"] == {"the map edge": "walk east"}


def test_mapping_key_inside_a_list_is_relabeled():
    frame = _frame(
        [],
        context={"navigation": {"blocked": [{"edge:E:3:45": "blocked by a ledge"}]}},
    )
    payload = to_system_one_payload(frame)
    assert_payload_clean(payload, frame)
    assert payload["state"]["navigation"]["blocked"] == [{"the map edge": "blocked by a ledge"}]


def test_colliding_mapping_keys_stay_distinct():
    frame = _frame(
        [],
        context={"steps": {"edge:E:3:45": "east", "edge:W:3:12": "west", "cut:9": "cut"}},
    )
    payload = to_system_one_payload(frame)
    assert_payload_clean(payload, frame)
    steps = payload["state"]["steps"]
    assert sorted(steps.values()) == ["cut", "east", "west"]
    assert len(steps) == 3


def test_criterion_text_with_executor_key_is_relabeled():
    option = Option(
        id="talk:2",
        label="Talk to the sailor",
        description="Talk to the sailor; the route needs cut:9 first.",
        legality=Legality.LEGAL,
        executor_ref="field.talk",
        executor_args={"npc": 2},
        postcondition_ref="pc.talk",
    )
    frame = _frame(["walk east"], options=(option,))
    payload = to_system_one_payload(frame)
    assert_payload_clean(payload, frame)
    assert "cut:9" not in payload["criteria"]["talk:2"]
    assert "the tree in front" in payload["criteria"]["talk:2"]


def test_guard_still_rejects_unsanitized_executor_key():
    frame = _frame(["walk east"])
    payload = to_system_one_payload(_frame(["walk east"]))
    payload["state"]["navigation"] = {"route": ["cut:9"]}
    with pytest.raises(PayloadLeakError):
        assert_payload_clean(payload, frame)
