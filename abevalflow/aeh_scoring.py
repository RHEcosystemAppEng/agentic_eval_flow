"""Shared evaluation policy and legacy AEH reward calculations."""

from __future__ import annotations

from math import isfinite
from pathlib import Path
from typing import Any

import yaml

DEFAULT_AEH_THRESHOLD = 0.5


def pairwise_outcome(
    wins_a: int,
    wins_b: int,
    ties: int = 0,
    errors: int = 0,
    *,
    threshold: float = DEFAULT_AEH_THRESHOLD,
) -> dict[str, Any]:
    """Compute honest pairwise win-rate and pass/fail.

    - Denominator includes ties and errors (errors are non-wins).
    - All-ties (no decisive outcomes, no errors) still passes.
    - All-errors does not get the all-ties exception.
    """
    wins_a = int(wins_a or 0)
    wins_b = int(wins_b or 0)
    ties = int(ties or 0)
    errors = int(errors or 0)
    total = wins_a + wins_b + ties + errors
    decisive = wins_a + wins_b
    win_rate = (wins_a / total) if total > 0 else 0.0
    all_ties = decisive == 0 and ties > 0 and errors == 0
    passed = all_ties or (decisive > 0 and win_rate >= threshold)
    return {
        "wins_a": wins_a,
        "wins_b": wins_b,
        "ties": ties,
        "errors": errors,
        "total": total,
        "decisive": decisive,
        "win_rate": win_rate,
        "all_ties": all_ties,
        "passed": passed,
        "threshold": threshold,
        "recommendation": "pass" if passed else "fail",
    }


def pairwise_decision(
    comparison: dict, threshold: float, treatment_reward: float | None, minimum_reward: float | None
) -> dict:
    """Use the same pass conditions for run reports and scorecards."""
    outcome = pairwise_outcome(
        comparison.get("wins_a", 0),
        comparison.get("wins_b", 0),
        comparison.get("ties", 0),
        comparison.get("errors", 0),
        threshold=threshold,
    )
    reason = f"Treatment pairwise win rate {outcome['win_rate']:.3f} (threshold {threshold:.3f})."
    reward_passed = None
    if minimum_reward is not None:
        reward_passed = treatment_reward is not None and treatment_reward >= minimum_reward
        if treatment_reward is None:
            reason = "Treatment reward is unavailable. The absolute quality threshold cannot be assessed."
        elif not reward_passed:
            reason = f"Treatment reward {treatment_reward:.3f} is below the absolute threshold {minimum_reward:.3f}."
        else:
            reason = f"Treatment reward {treatment_reward:.3f} meets {minimum_reward:.3f}. {reason}"
    return {
        **outcome,
        "pairwise_recommendation": outcome["recommendation"],
        "absolute_reward_passed": reward_passed,
        "recommendation": "fail" if reward_passed is False else outcome["recommendation"],
        "reason": reason,
    }


def numeric_judge_is_low(value: int | float, score_range: tuple[float, float] | None = None) -> bool:
    return _normalize_numeric_value(value, score_range) < 0.5


def load_scoring_config(path: Path | None) -> tuple[dict[str, tuple[float, float]], dict[str, float], bool]:
    """Read each arm once. Declared ranges disambiguate unit scores and Likert ratings."""
    try:
        data = yaml.safe_load(path.read_text()) if path else {}
    except (OSError, yaml.YAMLError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    ranges = _judge_score_ranges(data.get("judges"))
    reward = data.get("reward")
    weights = reward.get("weights") if isinstance(reward, dict) else None
    if not isinstance(weights, dict):
        return ranges, {}, False
    result: dict[str, float] = {}
    for name, raw_weight in weights.items():
        try:
            weight = float(raw_weight)
        except (TypeError, ValueError):
            continue
        if name and weight > 0:
            result[str(name)] = weight
    return ranges, result, reward.get("gate", True) is True


def _judge_score_ranges(judges: Any) -> dict[str, tuple[float, float]]:
    if not isinstance(judges, list):
        return {}
    ranges: dict[str, tuple[float, float]] = {}
    for judge in judges:
        if not isinstance(judge, dict):
            continue
        name = judge.get("name")
        score_range = judge.get("score_range")
        if not name or not isinstance(score_range, (list, tuple)) or len(score_range) != 2:
            continue
        try:
            lo, hi = float(score_range[0]), float(score_range[1])
        except (TypeError, ValueError):
            continue
        ranges[str(name)] = (lo, hi)
    return ranges


def judge_skipped_by_condition(result: Any) -> bool:
    """Recognize the explicit skip record emitted by the pinned AEH scorer."""
    if not isinstance(result, dict) or "value" not in result or result["value"] is not None:
        return False
    rationale = result.get("rationale")
    return (
        not result.get("error")
        and not result.get("error_type")
        and isinstance(rationale, str)
        and rationale.startswith("Skipped: condition '")
        and rationale.endswith("' is false")
    )


def _normalize_numeric_value(
    value: int | float,
    score_range: tuple[float, float] | None = None,
) -> float:
    """Normalize legacy scores. An undeclared integer 1 is the Likert floor."""
    if isinstance(value, bool):
        return 1.0 if value else 0.0
    if score_range is not None:
        lo, hi = score_range
        if hi > lo:
            return max(0.0, min(1.0, (float(value) - lo) / (hi - lo)))
    if isinstance(value, int) and 1 <= value <= 5:
        return (value - 1) / 4.0
    v = float(value)
    if 0.0 <= v <= 1.0:
        return v
    if 1.0 < v <= 5.0:
        return (v - 1.0) / 4.0
    return v


def _judge_errored(result: Any) -> bool:
    return (
        isinstance(result, dict)
        and bool(result.get("error") or result.get("error_type"))
        and result.get("value") is None
    )


def _value(record):
    return record.get("value") if isinstance(record, dict) else record


def _number(value) -> bool:
    return type(value) in (int, float) and isfinite(value)


def native_case_reward(case: dict, reward: Any, weights: dict[str, float]) -> float | None:
    """Use AEH's computed reward, subject to the catalog's evidence requirements."""
    if not _number(reward) or not 0 <= reward <= 1 or not isinstance(case, dict):
        return None
    required = weights or case
    applicable = [case.get(name) for name in required if not judge_skipped_by_condition(case.get(name))]
    if not applicable or any(_value(item) is None or _judge_errored(item) for item in applicable):
        return None
    return float(reward)


def case_reward_from_judges(
    case_data: Any,
    score_ranges: dict[str, tuple[float, float]] | None = None,
    judge_weights: dict[str, float] | None = None,
    gate: bool = False,
) -> float | None:
    """Replay older summaries that predate the native per-case reward field."""
    if not isinstance(case_data, dict):
        return None
    if not judge_weights and _number(case_data.get("reward")):
        return float(case_data["reward"])

    ranges = score_ranges or {}
    if judge_weights:
        applicable = {
            name: weight
            for name, weight in judge_weights.items()
            if weight > 0 and not judge_skipped_by_condition(case_data.get(name))
        }
        if not applicable:
            return None
        total = 0.0
        for name, weight in applicable.items():
            value = _value(case_data.get(name))
            if not isinstance(value, bool) and not _number(value):
                return None
            total += weight * _normalize_numeric_value(value, ranges.get(name))
        if gate and any(_value(record) is False for record in case_data.values()):
            return 0.0
        return total / sum(applicable.values())

    checks, numeric = [], []
    for name, result in case_data.items():
        value = _value(result)
        if isinstance(value, bool):
            checks.append(value)
        elif _number(value):
            numeric.append(_normalize_numeric_value(value, ranges.get(name)))
    if numeric:
        return sum(numeric) / len(numeric) if all(checks) else 0.0
    if not checks or any(
        _judge_errored(r) and r.get("judge_type") not in ("check", "builtin") for r in case_data.values()
    ):
        return None
    return float(all(checks))
