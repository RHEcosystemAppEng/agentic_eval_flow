"""Translate a normalized AEH report into the evaluation gate and findings."""

from typing import Any

from abevalflow.aeh_scoring import DEFAULT_AEH_THRESHOLD, numeric_judge_is_low, pairwise_decision
from abevalflow.gates.base import Finding, GateResult, GateType, Severity
from abevalflow.observability.decorators import timed_gate
from abevalflow.schemas import GatePolicy


@timed_gate
def evaluation_gate(
    raw_result: dict[str, Any],
    policy: GatePolicy,
) -> GateResult:
    """Convert AEH result to GateResult.

    For single-run mode, uses mean_reward vs threshold.
    For pairwise mode, uses win_rate (treatment wins / total) vs threshold.
    """
    mode = raw_result.get("mode", "single")

    if mode == "pairwise":
        return _handle_pairwise_result(raw_result, policy)

    return _handle_single_result(raw_result, policy)


def _handle_single_result(
    raw_result: dict[str, Any],
    policy: GatePolicy,
) -> GateResult:
    """Handle single-run result."""
    gate_policy = policy.get_gate_policy("evaluation")
    threshold = gate_policy.threshold if gate_policy.threshold is not None else DEFAULT_AEH_THRESHOLD

    mean_reward = raw_result.get("mean_reward")
    if mean_reward is None:
        summary = raw_result.get("summary") or {}
        treatment = summary.get("treatment") or {}
        mean_reward = treatment.get("mean_reward")
    findings = _extract_findings_single(raw_result)
    judge_errors = [f for f in findings if f.rule_id == "aeh-judge-error"]
    passed = mean_reward is not None and mean_reward >= threshold
    # GateResult.score is a required float; None (judge errors) is not a
    # quality score of 0.0 — call that out in the message.
    score = float(mean_reward) if mean_reward is not None else 0.0

    judges = raw_result.get("judges") or {}
    if not judges:
        summary = raw_result.get("summary") or {}
        judges = summary.get("judges") or {}
    judge_summary = _format_judge_summary(judges)
    per_case = raw_result.get("per_case") or {}

    if mean_reward is None and judge_errors:
        message = (
            f"AEH single: mean_reward unavailable — {len(judge_errors)} judge "
            f"error(s), not a quality score of 0.0 (threshold={threshold:.2f})"
        )
    else:
        reward_str = f"{mean_reward:.3f}" if mean_reward is not None else "None"
        message = f"AEH single: mean_reward={reward_str} (threshold={threshold:.2f})"
    if judge_summary:
        message += f" | {judge_summary}"

    return GateResult(
        gate_type=GateType.ENGINE,
        gate_name="evaluation",
        policy_key="aeh",
        passed=passed,
        score=score,
        mode=gate_policy.mode,
        threshold=threshold,
        findings=findings,
        details={
            "engine": "aeh",
            "mode": "single",
            "comparison": "single",
            "scoring_unavailable": mean_reward is None,
            "judges": judges,
            "per_case": per_case,
            "run_metrics": raw_result.get("run_metrics"),
            "execution": raw_result.get("execution"),
            "aeh_warnings": raw_result.get("aeh_warnings", []),
        },
        message=message,
    )


def _handle_pairwise_result(
    raw_result: dict[str, Any],
    policy: GatePolicy,
) -> GateResult:
    """Compare treatment A with control B, including errors and ties in the denominator."""
    gate_policy = policy.get_gate_policy("evaluation")

    # Use default pairwise threshold if not specified
    threshold = gate_policy.threshold
    if threshold is None:
        threshold = DEFAULT_AEH_THRESHOLD

    pairwise = raw_result.get("pairwise", {})
    treatment = raw_result.get("treatment") or {}
    mean_reward = treatment.get("mean_reward", raw_result.get("mean_reward"))
    minimum_reward = gate_policy.minimum_reward
    outcome = pairwise_decision(pairwise, threshold, mean_reward, minimum_reward)
    passed = outcome["recommendation"] == "pass"
    wins_a, ties, errors = outcome["wins_a"], outcome["ties"], outcome["errors"]
    total, win_rate = outcome["total"], outcome["win_rate"]
    findings = _extract_findings_pairwise(raw_result)

    # Include stability info if present
    stability = pairwise.get("stability")
    stability_note = ""
    if stability:
        agreement = stability.get("agreement_rate", 0) * 100
        stability_note = f" | stability={agreement:.0f}%"

    message = (
        f"AEH pairwise: treatment wins {wins_a}/{total} ({win_rate:.0%}) | ties={ties}, errors={errors}{stability_note}"
    )
    score = win_rate
    score_threshold = threshold
    score_method = "pairwise_win_rate"
    if minimum_reward is not None:
        score = float(mean_reward) if mean_reward is not None else 0.0
        score_threshold = minimum_reward
        score_method = "mean_reward"
        reward_text = f"{mean_reward:.3f}" if mean_reward is not None else "unavailable"
        message = (
            f"AEH pairwise: treatment mean_reward={reward_text} (minimum={minimum_reward:.3f}); "
            f"win_rate={win_rate:.0%} ({wins_a}/{total}, threshold={threshold:.0%})"
            f" | ties={ties}, errors={errors}{stability_note}"
        )

    return GateResult(
        gate_type=GateType.ENGINE,
        gate_name="evaluation",
        policy_key="aeh",
        passed=passed,
        score=score,
        mode=gate_policy.mode,
        threshold=score_threshold,
        findings=findings,
        details={
            "engine": "aeh",
            "mode": "pairwise",
            "pairwise": pairwise,
            "treatment": treatment,
            "control": raw_result.get("control"),
            "mean_reward": mean_reward,
            "score_method": score_method,
            "pairwise_threshold": threshold,
            "minimum_reward": minimum_reward,
            "recommendation_reason": outcome["reason"],
            "scoring_unavailable": (mean_reward is None if minimum_reward is not None else total == errors),
            "aeh_warnings": raw_result.get("aeh_warnings", []),
        },
        message=message,
    )


def _format_judge_summary(judges: dict[str, Any]) -> str:
    """Format judge results without assuming type.

    Handles all judge types: check, llm, builtin, code.
    Each judge entry can be a dict with mean/pass_rate or a raw value.
    """
    parts = []
    for name, data in judges.items():
        if isinstance(data, dict):
            if "pass_rate" in data and data["pass_rate"] is not None:
                parts.append(f"{name}={data['pass_rate']:.0%}")
            elif "mean" in data and data["mean"] is not None:
                parts.append(f"{name}={data['mean']:.2f}")
        elif isinstance(data, (int, float)):
            parts.append(f"{name}={data:.2f}")
    return ", ".join(parts) if parts else ""


def _extract_findings_single(raw_result: dict[str, Any]) -> list[Finding]:
    """Extract findings from single-run per-case results.

    Handles two per_case formats:
    1. Simple format (from old tests/simple aggregation):
       {"case-001": {"reward": 0.3}}
    2. Nested AEH format (from real AEH output):
       {"case-001": {"judge_name": {"value": True/False or 1-5, ...}}}
    """
    findings = []
    per_case = raw_result.get("per_case", {})
    ranges = (raw_result.get("scoring") or {}).get("score_ranges", {})

    for case_id, case_data in per_case.items():
        if not isinstance(case_data, dict):
            continue

        # Check for simple format first (has 'reward' key directly)
        if "reward" in case_data or "mean_reward" in case_data:
            reward = case_data.get("reward", case_data.get("mean_reward", 1.0))
            if isinstance(reward, (int, float)) and reward < 0.5:
                severity = Severity.HIGH if reward < 0.25 else Severity.MEDIUM
                findings.append(
                    Finding(
                        severity=severity,
                        message=f"Case {case_id} scored low: reward={reward:.2f}",
                        location=case_id,
                        rule_id="aeh-low-reward",
                    )
                )
            continue

        # Nested AEH format - iterate over judges
        for judge_name, judge_result in case_data.items():
            if not isinstance(judge_result, dict):
                continue

            value = judge_result.get("value")
            error = judge_result.get("error")

            if error:
                findings.append(
                    Finding(
                        severity=Severity.HIGH,
                        message=f"Case {case_id} judge '{judge_name}' error: {error}",
                        location=f"{case_id}/{judge_name}",
                        rule_id="aeh-judge-error",
                    )
                )
            elif value is False:
                findings.append(
                    Finding(
                        severity=Severity.MEDIUM,
                        message=f"Case {case_id} judge '{judge_name}' failed",
                        location=f"{case_id}/{judge_name}",
                        rule_id="aeh-judge-failed",
                    )
                )
            elif (
                isinstance(value, (int, float))
                and not isinstance(value, bool)
                and numeric_judge_is_low(value, ranges.get(judge_name))
            ):
                severity = (
                    Severity.HIGH
                    if (isinstance(value, int) and value < 2) or (isinstance(value, float) and value < 0.25)
                    else Severity.MEDIUM
                )
                findings.append(
                    Finding(
                        severity=severity,
                        message=f"Case {case_id} judge '{judge_name}' scored low: {value}",
                        location=f"{case_id}/{judge_name}",
                        rule_id="aeh-low-score",
                    )
                )

    return findings


def _extract_findings_pairwise(raw_result: dict[str, Any]) -> list[Finding]:
    """Extract findings from pairwise comparison results."""
    findings = []
    pairwise = raw_result.get("pairwise", {})
    per_case = pairwise.get("per_case", [])

    for case_result in per_case:
        if not isinstance(case_result, dict):
            continue

        case_id = case_result.get("case_id", "unknown")
        winner = case_result.get("winner")
        error = case_result.get("error")

        if error:
            findings.append(
                Finding(
                    severity=Severity.HIGH,
                    message=f"Case {case_id} comparison error: {error}",
                    location=case_id,
                    rule_id="aeh-pairwise-error",
                )
            )
        elif winner == "B":
            findings.append(
                Finding(
                    severity=Severity.MEDIUM,
                    message=f"Case {case_id}: control beat treatment",
                    location=case_id,
                    rule_id="aeh-control-wins",
                )
            )

    disagreement = _pairwise_grounded_disagreement(raw_result, pairwise)
    if disagreement is not None:
        findings.append(disagreement)

    return findings


def _pairwise_grounded_disagreement(
    raw_result: dict[str, Any],
    pairwise: dict[str, Any],
) -> Finding | None:
    """Flag disagreement between pairwise preference and independently scored rewards."""
    wins_a = pairwise.get("wins_a", 0) or 0
    wins_b = pairwise.get("wins_b", 0) or 0
    if wins_a == wins_b:
        return None
    pairwise_winner = "A" if wins_a > wins_b else "B"

    t_mean = (raw_result.get("treatment") or {}).get("mean_reward")
    c_mean = (raw_result.get("control") or {}).get("mean_reward")
    if t_mean is None or c_mean is None or t_mean == c_mean:
        return None
    grounded_winner = "A" if t_mean > c_mean else "B"

    if pairwise_winner == grounded_winner:
        return None

    return Finding(
        severity=Severity.HIGH,
        message=(
            f"Pairwise judge favors {pairwise_winner} ({wins_a} vs {wins_b} decisive wins), but "
            f"each arm's own grounded mean_reward favors {grounded_winner} "
            f"(treatment={t_mean:.3f}, control={c_mean:.3f}). Review the case "
            "annotations and per-case pairwise reasoning before "
            "trusting this recommendation."
        ),
        location="pairwise",
        rule_id="aeh-pairwise-grounded-disagreement",
    )
