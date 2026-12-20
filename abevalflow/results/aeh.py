"""Normalize AEH evidence for the marketplace report and scorecard."""

import json
import logging
import statistics
from collections import Counter
from pathlib import Path
from typing import Any

import yaml

from abevalflow.aeh_scoring import (
    DEFAULT_AEH_THRESHOLD,
    _judge_errored,
    judge_skipped_by_condition,
    load_scoring_config,
    native_case_reward,
    pairwise_decision,
)
from abevalflow.aeh_scoring import (
    case_reward_from_judges as _case_reward,
)

logger = logging.getLogger(__name__)


_EXECUTION_KEYS = ("execution_mode", "agent", "n_cases", "n_failed", "wall_clock_s")


def evaluation_reason(report: dict, threshold: float) -> str:
    """Summarize policy and runtime evidence without logging judge response bodies."""
    summary = report.get("summary", {})
    reward = summary.get("treatment", {}).get("mean_reward")
    measured = f"Treatment mean reward {reward:.3f}" if reward is not None else "Treatment mean reward unavailable"
    parts = [summary.get("recommendation_reason") or f"{measured} (threshold {threshold:.3f})"]
    if (report.get("pairwise") or {}).get("errors"):
        parts.append(f"Pairwise judge errors: {report['pairwise']['errors']}")
    for arm, trials in report.get("trials", {}).items():
        execution = (report.get(arm) or {}).get("execution") or (report.get("execution") if arm == "treatment" else {})
        if not trials and not execution:
            continue
        stats = summary.get(arm, {})
        errors = Counter()
        failures = Counter()
        for trial in trials:
            for name, judge in (trial.get("judges") or {}).items():
                if _judge_errored(judge):
                    errors[name] += 1
                elif isinstance(judge, dict) and judge.get("value") is False:
                    failures[name] += 1
        description = f"{arm}: {stats.get('n_failed', 0)} failed case(s), {stats.get('n_errors', 0)} unscored"
        for label, counts in (("judge errors", errors), ("failed checks", failures)):
            if counts:
                description += f", {label} " + ", ".join(f"{name} ({n})" for name, n in counts.most_common(4))
        cases = [trial["trial_name"] for trial in trials if trial.get("reward") in (0, None)]
        if cases:
            description += f", cases {', '.join(cases[:3])}"
        if execution and (execution.get("n_infra_errors") or execution.get("n_trial_errors")):
            description += (
                f", infrastructure errors {execution.get('n_infra_errors') or 0}, "
                f"trial errors {execution.get('n_trial_errors') or 0}"
            )
        parts.append(description)
    return "; ".join(parts)


def _load_execution_metadata(run_dir: Path) -> dict[str, Any]:
    """Load execution metadata from run_result.json.

    AEH execution fields (execution_mode,
    agent, n_cases, n_failed, wall_clock_s) are included when present.
    """
    run_result_path = run_dir / "run_result.json"
    if not run_result_path.exists():
        return {}

    try:
        run_result = json.loads(run_result_path.read_text())
        duration = run_result.get("duration_s")
        if duration is None:
            duration = run_result.get("wall_clock_s")
        meta: dict[str, Any] = {
            "duration_s": duration,
            "cost_usd": run_result.get("cost_usd"),
            "tokens": run_result.get("token_usage"),
            "harbor_job_dir": run_result.get("harbor_job_dir"),
            "num_turns": run_result.get("num_turns"),
            "n_infra_errors": run_result.get("n_infra_errors"),
            "n_trial_errors": run_result.get("n_trial_errors"),
        }
        for key in _EXECUTION_KEYS:
            if key in run_result:
                meta[key] = run_result[key]
        if "n_cases" not in meta and run_result.get("num_cases") is not None:
            meta["n_cases"] = run_result["num_cases"]
        return meta
    except (json.JSONDecodeError, OSError) as e:
        logger.warning("Failed to load run_result.json: %s", e)
        return {}


def _compact_judge(result: Any) -> dict[str, Any] | Any:
    """Keep score values, components and errors; leave bulky narrative output in the source report."""
    if not isinstance(result, dict):
        return result
    compact: dict[str, Any] = {}
    if "value" in result:
        compact["value"] = result["value"]
    if error := result.get("error") or result.get("error_type"):
        compact["error"] = str(error)
    if judge_skipped_by_condition(result):
        compact["rationale"] = result["rationale"]
    if result.get("judge_type"):
        compact["judge_type"] = result["judge_type"]
    for key in ("scores", "subscores", "dimensions", "criteria", "score_range", "weight", "aggregation"):
        if key in result:
            compact[key] = result[key]
    return compact


def _compact_per_case(per_case: Any) -> dict[str, Any]:
    if not isinstance(per_case, dict):
        return {}
    out: dict[str, Any] = {}
    for case_id, case_data in per_case.items():
        if not isinstance(case_data, dict):
            out[str(case_id)] = case_data
            continue
        out[str(case_id)] = {key: _compact_judge(val) if key != "reward" else val for key, val in case_data.items()}
    return out


def _parse_optional_float(value: Any) -> float | None:
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _mean_reward(run_dir: Path, summary: dict, trials: list[dict], require_complete: bool) -> float | None:
    """Live and weighted scores require complete applicable evidence for every case."""
    scores = [trial["reward"] for trial in trials if trial["reward"] is not None]
    if require_complete:
        return statistics.mean(scores) if scores and len(scores) == len(trials) else None
    if not scores and any(
        _judge_errored(rec) and rec.get("judge_type") not in ("check", "builtin")
        for trial in trials
        for rec in (trial["judges"] or {}).values()
    ):
        return None
    declared = _parse_optional_float(summary.get("mean_reward"))
    if declared is None:
        try:
            run = json.loads((run_dir / "run_result.json").read_text())
            if isinstance(run, dict):
                declared = _parse_optional_float(run.get("mean_reward"))
        except (OSError, ValueError):
            pass
    if declared is not None:
        return declared
    return statistics.mean(scores) if scores else None


def _trials_from_per_case(
    per_case: Any,
    score_ranges: dict[str, tuple[float, float]] | None = None,
    judge_weights: dict[str, float] | None = None,
    gate: bool = False,
    native: dict | None = None,
) -> list[dict[str, Any]]:
    """Map AEH per_case dict → TrialResult-shaped list for report.json."""
    if not isinstance(per_case, dict):
        return []
    trials: list[dict[str, Any]] = []
    for case_id, case_data in per_case.items():
        judges = None
        if isinstance(case_data, dict):
            judges = {key: _compact_judge(val) for key, val in case_data.items() if key != "reward"} or None
        trials.append(
            {
                "trial_name": str(case_id),
                "reward": (
                    native_case_reward(case_data, native.get(case_id), judge_weights or {})
                    if native is not None
                    else _case_reward(case_data, score_ranges, judge_weights, gate)
                ),
                "judges": judges,
            }
        )
    return trials


def _grounded_variant_stats(trials: list[dict[str, Any]]) -> dict[str, Any]:
    """Compute each arm's pass rate from its own scored cases, independently of pairwise wins."""
    case_rewards = [trial["reward"] for trial in trials if trial["reward"] is not None]
    n_total = len(trials)
    n_passed = sum(reward > 0 for reward in case_rewards)
    n_errors = n_total - len(case_rewards)
    n_failed = len(case_rewards) - n_passed
    return {
        "n_trials": n_total,
        "n_passed": n_passed,
        "n_failed": n_failed,
        "n_errors": n_errors,
        "pass_rate": (n_passed / n_total) if n_total > 0 else 0.0,
        "median_reward": statistics.median(case_rewards) if case_rewards else None,
        "std_reward": statistics.stdev(case_rewards) if len(case_rewards) > 1 else None,
    }


def read_arm(directory: Path, config: Path | None, summary: dict) -> tuple[dict, list[dict], dict]:
    """Compute case rewards once for the report, pass rates, uplift and gate."""
    ranges, weights, gate = load_scoring_config(config)
    cases = summary.get("per_case") or {}
    native = summary.get("case_rewards")
    trials = _trials_from_per_case(cases, ranges, weights, gate, native)
    reward = _mean_reward(directory, summary, trials, native is not None or bool(weights))
    method = "weighted_configured_judges_v2" if weights else "numeric_mean_with_boolean_gates_v1"
    arm = {
        "run_id": summary.get("run_id", directory.name),
        "mean_reward": reward,
        "scoring": {
            "score_ranges": ranges,
            "judge_weights": weights,
            "gate": gate,
            "case_reward_method": "aeh_verifier" if native is not None else method,
        },
        "judges": summary.get("judges") or {},
        "per_case": _compact_per_case(cases),
        "run_metrics": summary.get("run_metrics"),
        "execution": _load_execution_metadata(directory),
    }
    return arm, trials, {**_grounded_variant_stats(trials), "mean_reward": reward}


def aggregate_single_run(
    run_dir: Path,
    *,
    submission_name: str | None = None,
    threshold: float = DEFAULT_AEH_THRESHOLD,
    eval_engine: str = "aeh",
    config_path: Path | None = None,
) -> dict[str, Any]:
    """Read one AEH harness run directory and produce report dict.

    AEH output layout (from harbor.run):
        <run_dir>/summary.yaml      # run_id, judges, per_case, run_metrics
        <run_dir>/run_result.json   # duration, cost, tokens, mean_reward
        <run_dir>/cases/...         # per-case artifacts

    Args:
        run_dir: Path to the AEH run output directory
        submission_name: Override for report submission_name (Tekton param)
        threshold: Pass/fail threshold for mean_reward (matches GatePolicy default)
        config_path: Path to this run's eval.yaml, used to read each judge's
            declared ``score_range`` so a bare numeric value like ``1`` is
            normalized unambiguously instead of guessed (see
            ``abevalflow.aeh_scoring.load_scoring_config``)

    Returns:
        Dict in Agentic Eval Flow report format with full judge metadata
    """
    summary_path = run_dir / "summary.yaml"

    if not summary_path.exists():
        raise FileNotFoundError(f"summary.yaml not found in {run_dir}")

    summary = yaml.safe_load(summary_path.read_text()) or {}
    arm, trials, stats = read_arm(run_dir, config_path, summary)
    mean_reward = arm["mean_reward"]
    warnings: list[str] = []
    judge_error_count = sum(_judge_errored(rec) for trial in trials for rec in (trial["judges"] or {}).values())
    if judge_error_count:
        warnings.append(f"{judge_error_count} judge error(s) excluded from mean_reward (not scored as 0.0 quality)")
    if mean_reward is None and judge_error_count:
        warnings.append("mean_reward unavailable because scoring judges errored")

    recommendation = "pass" if (mean_reward is not None and mean_reward >= threshold) else "fail"
    resolved_name = submission_name or run_dir.parent.name

    return {
        "submission_name": resolved_name,
        "provenance": {
            "eval_engine": eval_engine,
            "pipeline_run_id": summary.get("run_id", run_dir.name),
        },
        "summary": {
            "treatment": stats,
            "control": {**_grounded_variant_stats([]), "mean_reward": None},
            "uplift": None,
            "mean_reward_gap": None,
            "recommendation": recommendation,
        },
        "trials": {
            "treatment": trials,
            "control": [],
        },
        "eval_engine": eval_engine,
        "mode": "single",
        **arm,
        "pass_rate": stats["pass_rate"],
        "total_cases": len(trials),
        "passed_cases": stats["n_passed"],
        "aeh_warnings": warnings,
        "recommendation": recommendation,
    }


def aggregate_pairwise_run(
    treatment_dir: Path,
    control_dir: Path,
    *,
    submission_name: str | None = None,
    threshold: float = DEFAULT_AEH_THRESHOLD,
    minimum_reward: float | None = None,
    eval_engine: str = "aeh",
    treatment_config_path: Path | None = None,
    control_config_path: Path | None = None,
    expected_cases: set[str] | None = None,
) -> dict[str, Any]:
    """Read pairwise AEH run directories and produce report dict.

    Pairwise mode expects:
        - Two run directories (treatment and control)
        - Treatment summary.yaml contains `pairwise` section from score.py pairwise

    Args:
        treatment_dir: Path to the treatment (A) run directory
        control_dir: Path to the control (B) run directory
        submission_name: Override for report submission_name (Tekton param)
        threshold: Pass/fail win-rate threshold (matches GatePolicy / engine)
        treatment_config_path: Path to eval-treatment.yaml, used to read each
            judge's declared ``score_range`` for unambiguous reward
            normalization (see ``abevalflow.aeh_scoring.load_scoring_config``)
        control_config_path: Path to eval-control.yaml, same purpose as above

    Returns:
        Dict in Agentic Eval Flow report format with pairwise results
    """
    treatment_summary_path = treatment_dir / "summary.yaml"
    control_summary_path = control_dir / "summary.yaml"

    if not treatment_summary_path.exists():
        raise FileNotFoundError(f"summary.yaml not found in {treatment_dir}")

    treatment_summary = yaml.safe_load(treatment_summary_path.read_text()) or {}

    control_summary = yaml.safe_load(control_summary_path.read_text()) if control_summary_path.exists() else {}
    treatment, treatment_trials, treatment_stats = read_arm(treatment_dir, treatment_config_path, treatment_summary)
    control, control_trials, control_stats = read_arm(control_dir, control_config_path, control_summary or {})
    treatment_mean_reward = treatment["mean_reward"]
    control_mean_reward = control["mean_reward"]

    pairwise = treatment_summary.get("pairwise", {})
    outcome = pairwise_decision(pairwise, threshold, treatment_mean_reward, minimum_reward)
    cases_compared = pairwise.get("cases_compared", outcome["total"])
    recommendation = outcome["recommendation"]

    resolved_name = submission_name or treatment_dir.parent.name
    paired = bool(treatment_trials) and not (control_stats["n_errors"] or treatment_stats["n_errors"])
    paired = paired and treatment["per_case"].keys() == control["per_case"].keys()
    if expected_cases is not None:
        paired = paired and treatment["per_case"].keys() == expected_cases
    mean_reward_gap = (
        treatment_mean_reward - control_mean_reward
        if treatment_mean_reward is not None and control_mean_reward is not None
        else None
    )
    return {
        "submission_name": resolved_name,
        "provenance": {
            "eval_engine": eval_engine,
            "pipeline_run_id": treatment_summary.get("run_id", treatment_dir.name),
        },
        "summary": {
            "treatment": treatment_stats,
            "control": control_stats,
            "uplift": treatment_stats["pass_rate"] - control_stats["pass_rate"] if paired else None,
            "mean_reward_gap": mean_reward_gap,
            "recommendation": recommendation,
            "recommendation_reason": outcome["reason"],
        },
        "trials": {
            "treatment": treatment_trials,
            "control": control_trials,
        },
        "eval_engine": eval_engine,
        "mode": "pairwise",
        "treatment": treatment,
        "control": control,
        "pairwise": {
            "run_a": pairwise.get("run_a", treatment_dir.name),
            "run_b": pairwise.get("run_b", control_dir.name),
            "cases_compared": cases_compared,
            "wins_a": outcome["wins_a"],
            "wins_b": outcome["wins_b"],
            "ties": outcome["ties"],
            "errors": outcome["errors"],
            "win_rate": outcome["win_rate"],
            "per_case": pairwise.get("per_case", []),
            "stability": pairwise.get("stability"),
        },
        "mean_reward": treatment_mean_reward,
        "minimum_reward_threshold": minimum_reward,
        "pairwise_recommendation": outcome["pairwise_recommendation"],
        "absolute_reward_passed": outcome["absolute_reward_passed"],
        "judges": treatment["judges"],
        "per_case": treatment["per_case"],
        "aeh_warnings": (["pairwise section missing from treatment summary.yaml"] if not pairwise else []),
        "recommendation": recommendation,
    }
