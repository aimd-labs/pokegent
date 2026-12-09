"""Classify a gameplay episode by its primary failure layer without inferring a cause.

The taxonomy is deliberately additive: it reuses the frozen :class:`~pokegent.errors.ErrorCode`
vocabulary, the option ``Legality`` surface and the existing producer-written failure facts.
Nothing here reads RAM, a save, a model response or a private log.  A caller supplies the
already-observed decision/result signals; ``None`` means "not established", never "false".

A missing prerequisite or an off-route model pick is only named when the producer supplied that
fact.  In particular, an absent ``offered`` flag cannot prove an option was filtered, and an
absent selected option cannot blame a model.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from enum import Enum
from typing import Any

from .errors import ErrorCode


class FailureLayer(str, Enum):
    """Primary gameplay-failure layers plus the no-failure control value."""

    OBSERVATION = "observation_missing_or_invalid"
    SCENE = "scene_recognition"
    OPTION = "option_missing_or_filtered"
    PREREQUISITE = "prerequisite_unavailable"
    MODEL = "model_choice_wrong"
    EXECUTOR = "executor_or_transition"
    VERIFICATION = "outcome_verification"
    TIMING = "timing_stale"
    UNKNOWN = "unknown_or_ambiguous"
    NONE = "none"


FAILURE_LAYERS = tuple(layer for layer in FailureLayer if layer is not FailureLayer.NONE)

_ALIASES = {
    "observation": FailureLayer.OBSERVATION,
    "missing_or_invalid_observation": FailureLayer.OBSERVATION,
    "observation_invalid": FailureLayer.OBSERVATION,
    "scene": FailureLayer.SCENE,
    "scene_unknown": FailureLayer.SCENE,
    "option": FailureLayer.OPTION,
    "missing_or_filtered_option": FailureLayer.OPTION,
    "option_missing": FailureLayer.OPTION,
    "prerequisite": FailureLayer.PREREQUISITE,
    "unavailable_prerequisite": FailureLayer.PREREQUISITE,
    "model": FailureLayer.MODEL,
    "wrong_model_choice": FailureLayer.MODEL,
    "model_choice": FailureLayer.MODEL,
    "executor": FailureLayer.EXECUTOR,
    "executor_transition": FailureLayer.EXECUTOR,
    "transition": FailureLayer.EXECUTOR,
    "verification": FailureLayer.VERIFICATION,
    "outcome_verification": FailureLayer.VERIFICATION,
    "timing": FailureLayer.TIMING,
    "stale_timing": FailureLayer.TIMING,
    "stale": FailureLayer.TIMING,
    "unknown": FailureLayer.UNKNOWN,
    "ambiguous": FailureLayer.UNKNOWN,
    "unknown_ambiguous": FailureLayer.UNKNOWN,
    "none": FailureLayer.NONE,
    "no_failure": FailureLayer.NONE,
    "success": FailureLayer.NONE,
}

# Fixed precedence when several producer facts are present.  The lower layer is the one that
# invalidates or precedes the downstream observation; the others stay visible as secondaries.
_PRECEDENCE = (
    FailureLayer.OBSERVATION,
    FailureLayer.SCENE,
    FailureLayer.TIMING,
    FailureLayer.PREREQUISITE,
    FailureLayer.OPTION,
    FailureLayer.MODEL,
    FailureLayer.VERIFICATION,
    FailureLayer.EXECUTOR,
)

_OBSERVATION_CODES = {ErrorCode.E_SNAPSHOT_INVALID.value}
_SCENE_CODES = {ErrorCode.E_SCENE_UNKNOWN.value, ErrorCode.E_SCENE_UNSUPPORTED.value}
_TIMING_CODES = {
    ErrorCode.E_STALE_SNAPSHOT.value,
    ErrorCode.E_SCENE_CHANGED.value,
    ErrorCode.E_FINGERPRINT_CHANGED.value,
    ErrorCode.E_SCENE_BUSY.value,
    ErrorCode.E_OPTION_GONE.value,
    ErrorCode.E_OPTION_CHANGED.value,
    ErrorCode.E_STALE_DECISION.value,
}
_OPTION_CODES = {
    ErrorCode.E_UNKNOWN_OPTION.value,
    ErrorCode.E_NOT_CHOOSEABLE.value,
    ErrorCode.E_CHOICE_NOT_IN_FRAME.value,
    ErrorCode.E_CHOICE_MALFORMED.value,
    ErrorCode.E_NO_LEGAL_OPTION.value,
}
_VERIFICATION_CODES = {
    ErrorCode.E_POSTCONDITION_NOT_MET.value,
    ErrorCode.E_UNKNOWN_POSTCONDITION.value,
}
_EXECUTOR_CODES = {
    ErrorCode.E_UNKNOWN_EXECUTOR_REF.value,
    ErrorCode.E_BAD_ARGS.value,
    ErrorCode.E_INPUT_REJECTED.value,
    ErrorCode.E_INTERRUPTED_SCENE.value,
    ErrorCode.E_WAIT_TIMEOUT_FRAMES.value,
    ErrorCode.E_WAIT_TIMEOUT_WALL.value,
    ErrorCode.E_BUDGET_EXCEEDED.value,
    ErrorCode.E_EMULATOR.value,
    # Historical failure-window facts use this spelling; it is not a frozen ErrorCode member.
    "E_EXECUTOR_FAILED",
}
_STATUSES = {"applied", "rejected", "interrupted", "timed_out", "uncertain"}

_GROUP_KEYS = ("signals", "observed", "expected", "selection", "result")
_MISSING = object()


def normalize_layer(value: FailureLayer | str, *, field: str = "layer") -> FailureLayer:
    """Return a canonical layer for a data-file value, without echoing a bad value."""
    if isinstance(value, FailureLayer):
        return value
    if not isinstance(value, str) or not value or len(value) > 80:
        raise ValueError(f"invalid {field}")
    if value in {layer.value for layer in FailureLayer}:
        return FailureLayer(value)
    token = value.removeprefix("FailureLayer.").strip().casefold().replace("-", "_")
    token = "_".join(token.split())
    layer = _ALIASES.get(token)
    if layer is None:
        try:
            layer = FailureLayer[token.upper()]
        except KeyError:
            raise ValueError(f"invalid {field}") from None
    return layer


def _merged(record: Mapping[str, Any]) -> dict[str, Any]:
    if not isinstance(record, Mapping):
        raise ValueError("invalid episode")
    merged: dict[str, Any] = {}
    for group in _GROUP_KEYS:
        value = record.get(group)
        if isinstance(value, Mapping):
            merged.update(value)
    for key, value in record.items():
        if key not in _GROUP_KEYS:
            merged[key] = value
    return merged


def _value(signals: Mapping[str, Any], *names: str) -> Any:
    for name in names:
        if name in signals:
            return signals[name]
    return _MISSING


def _boolean(value: Any, field: str) -> bool | None:
    if value is _MISSING or value is None:
        return None
    if type(value) is not bool:
        raise ValueError(f"invalid signal {field}")
    return value


def _identifier(value: Any, field: str) -> str | None:
    if value is _MISSING or value is None:
        return None
    if not isinstance(value, str) or not value or len(value) > 240:
        raise ValueError(f"invalid signal {field}")
    return value


def _status(value: Any) -> str | None:
    if value is _MISSING or value is None:
        return None
    if not isinstance(value, str) or value.casefold() not in _STATUSES:
        raise ValueError("invalid signal status")
    return value.casefold()


def _code(value: Any) -> str | None:
    if value is _MISSING or value is None:
        return None
    if isinstance(value, ErrorCode):
        return value.value
    if not isinstance(value, str) or not value or len(value) > 120:
        raise ValueError("invalid signal error_code")
    return value.rsplit(".", 1)[-1]


def _identifiers(value: Any, field: str) -> tuple[str, ...] | None:
    if value is _MISSING or value is None:
        return None
    if not isinstance(value, (list, tuple)):
        raise ValueError(f"invalid signal {field}")
    out = []
    for item in value:
        if not isinstance(item, str) or not item or len(item) > 240:
            raise ValueError(f"invalid signal {field}")
        out.append(item)
    return tuple(out)


@dataclass(frozen=True)
class Classification:
    """A deterministic, evidence-bound layer attribution."""

    primary: FailureLayer
    secondary: tuple[FailureLayer, ...]
    candidates: tuple[FailureLayer, ...]
    evidence_gaps: tuple[str, ...]

    @property
    def failure(self) -> bool:
        """True for every classified layer except the successful control value."""
        return self.primary is not FailureLayer.NONE


def classify_incident(episode: Mapping[str, Any]) -> Classification:
    """Classify one episode from producer-written signals.

    Accepted groups are ``signals``/``observed``/``expected``/``selection``/``result`` plus
    top-level aliases.  Unknown or contradictory gaps produce
    :attr:`FailureLayer.UNKNOWN`; they never become a guessed prerequisite, filtered option or
    model blame.
    """
    signals = _merged(episode)
    observation = _boolean(
        _value(signals, "observation_valid", "snapshot_valid", "valid_observation"),
        "observation_valid",
    )
    scene = _boolean(
        _value(signals, "scene_recognized", "scene_known", "recognized_scene"),
        "scene_recognized",
    )
    expected_legal = _boolean(
        _value(signals, "expected_legal", "legal_expected"), "expected_legal"
    )
    offered = _boolean(
        _value(signals, "offered", "option_offered", "expected_option_offered"), "offered"
    )
    expected_option = _identifier(
        _value(signals, "expected_option_id", "expected_option"), "expected_option_id"
    )
    selected_option = _identifier(
        _value(signals, "selected_option_id", "selected_option", "chosen_option_id"),
        "selected_option_id",
    )
    offered_ids = _identifiers(
        _value(signals, "offered_option_ids", "option_ids"), "offered_option_ids"
    )
    prerequisite = _boolean(
        _value(signals, "prerequisite_available", "prerequisite_met"),
        "prerequisite_available",
    )
    status = _status(_value(signals, "status", "action_status"))
    error_code = _code(_value(signals, "error_code", "code"))
    verified = _boolean(
        _value(signals, "verified_outcome", "outcome_verified", "verified"),
        "verified_outcome",
    )
    state_observed = _boolean(
        _value(signals, "expected_state_observed", "state_observed", "expected_observed"),
        "expected_state_observed",
    )
    stale = _boolean(
        _value(signals, "stale", "stale_decision", "frame_stale"), "stale"
    )
    ambiguous = _boolean(_value(signals, "ambiguous", "force_unknown"), "ambiguous")
    outcome = _identifier(_value(signals, "outcome"), "outcome")

    gaps = []
    for field, value in (
        ("observation_valid", observation),
        ("scene_recognized", scene),
        ("expected_legal", expected_legal),
        ("offered", offered),
        ("prerequisite_available", prerequisite),
    ):
        if value is None:
            gaps.append(field)
    if expected_option is not None and offered is True and selected_option is None:
        gaps.append("selected_option_id")
    if status is None and error_code is None and verified is None and state_observed is None:
        gaps.append("action_result")

    candidates: set[FailureLayer] = set()
    if observation is False or error_code in _OBSERVATION_CODES:
        candidates.add(FailureLayer.OBSERVATION)
    if scene is False or error_code in _SCENE_CODES:
        candidates.add(FailureLayer.SCENE)
    if stale is True or error_code in _TIMING_CODES:
        candidates.add(FailureLayer.TIMING)
    if prerequisite is False:
        candidates.add(FailureLayer.PREREQUISITE)

    option_missing = bool(
        error_code == ErrorCode.E_NO_LEGAL_OPTION.value
        or (expected_legal is True and offered is False)
        or (
            expected_legal is True
            and expected_option is not None
            and offered_ids is not None
            and expected_option not in offered_ids
        )
    )
    if option_missing:
        candidates.add(FailureLayer.OPTION)

    if error_code in _OPTION_CODES and error_code != ErrorCode.E_NO_LEGAL_OPTION.value:
        candidates.add(FailureLayer.OPTION)

    model_wrong = bool(
        observation is not False
        and scene is not False
        and stale is not True
        and expected_legal is True
        and offered is True
        and expected_option is not None
        and selected_option is not None
        and selected_option != expected_option
        and (offered_ids is None or selected_option in offered_ids)
    )
    if model_wrong:
        candidates.add(FailureLayer.MODEL)

    verification_failed = bool(
        (state_observed is True and verified is False)
        or (state_observed is True and status in {"interrupted", "timed_out", "uncertain"})
        or (status == "applied" and verified is False)
    )
    if verification_failed:
        candidates.add(FailureLayer.VERIFICATION)

    executor_failed = bool(
        status in {"rejected", "interrupted", "timed_out", "uncertain"}
        or error_code in _EXECUTOR_CODES
        or (state_observed is False and status == "applied" and verified is not True)
    )
    if executor_failed:
        candidates.add(FailureLayer.EXECUTOR)

    successful = bool(
        status == "applied"
        and verified is True
        and state_observed is True
        and observation is not False
        and scene is not False
        and stale is not True
        and (
            expected_option is None
            or (offered is True and selected_option == expected_option)
        )
    )

    if ambiguous is True:
        ordered = tuple(layer for layer in _PRECEDENCE if layer in candidates)
        return Classification(
            FailureLayer.UNKNOWN,
            ordered,
            ordered,
            tuple(gaps),
        )

    if not candidates:
        if successful and outcome in (None, "success"):
            return Classification(FailureLayer.NONE, (), (), tuple(gaps))
        return Classification(FailureLayer.UNKNOWN, (), (), tuple(gaps))

    ordered = tuple(layer for layer in _PRECEDENCE if layer in candidates)
    primary = ordered[0]
    secondary = tuple(layer for layer in ordered[1:] if layer is not primary)
    return Classification(primary, secondary, ordered, tuple(gaps))
