"""Explicit facts for the Compass AI Skill Scorecard.

Scores come from the same run evidence as latest_skill_scorecards, without
requiring a database connection. Compass owns the pass/fail thresholds.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from abevalflow.scorecard_values import check_score, score_100
from abevalflow.scoring import score_scan_findings
from abevalflow.validation.quality import SECURITY_RULES

if TYPE_CHECKING:
    from abevalflow.report import AnalysisResult
    from abevalflow.results.run import RunResult, StepResult
    from abevalflow.scorecard import Scorecard


LEGACY_SCORE_CONTRACT = "compass-skill-values/v1"
SCORE_CONTRACT = "compass-skill-values/v2"
SCORE_COLUMNS = (
    "valid-skill-structure",
    "security_scan_score_100",
    "quality_scan_score_100",
    "behavior_score_100",
    "skillsaw_finding_count",
    "skillspector_risk_score_100",
)
SCORE_CHECKS = (
    "valid-skill-structure",
    "basic-security-validation",
    "content-quality-review",
    "advanced-security-validation",
    "instruction-quality",
    "enterprise-behavioral-evaluation",
)


def _quality_findings(step: StepResult | None, output: str, rules: set[str]) -> tuple[list[dict], int] | None:
    """Return effective findings for these rules and the scanner-wide suppression count."""
    if step is None or step.status != "completed":
        return None
    metadata = step.details.get("scanner_metadata", {}).get(output, {})
    rules_checked = metadata.get("rules_checked")
    suppression_count = metadata.get("suppression_count")
    if (
        metadata.get("scanner") != "harness-eval"
        or not isinstance(rules_checked, list)
        or any(rule not in rules_checked for rule in rules)
        or type(suppression_count) is not int
        or suppression_count < 0
    ):
        return None
    findings = [
        finding
        for finding in step.details.get("findings", [])
        if finding.get("rule_id") in rules and str(finding.get("severity", "info")).lower() != "info"
    ]
    return findings, suppression_count


def _pairwise_uplift(report: AnalysisResult | None) -> float | None:
    """Measure paired pass-rate change for the same scored cases on both arms."""
    if report is None or report.mode != "pairwise":
        return None
    arm_trials = [report.trials.get(arm, []) for arm in ("treatment", "control")]
    case_ids = [{trial.trial_name for trial in trials} for trials in arm_trials]
    if not case_ids[0] or case_ids[0] != case_ids[1]:
        return None
    if any(len(trials) != len(ids) for trials, ids in zip(arm_trials, case_ids, strict=True)):
        return None
    if any(trial.reward is None for trials in arm_trials for trial in trials):
        return None
    return round(100 * report.summary.uplift, 1)


def build_skill_values(
    scorecard: Scorecard | None,
    result: RunResult,
    report: AnalysisResult | None,
) -> dict[str, dict[str, Any]]:
    """Canonical observations shared by Compass and signed Component evidence.

    This does not depend on publication configuration or a database connection.
    Availability describes measured evidence, independently of pass thresholds.
    """
    if scorecard and (scorecard.pipeline_run_id != result.run_id or scorecard.submission_name != result.skill):
        raise ValueError("Scorecard belongs to a different run or skill")
    if report and report.submission_name != result.skill:
        raise ValueError("Behavioral report belongs to a different skill")
    if scorecard and scorecard.provenance.get("commit_sha") not in {None, result.source_revision}:
        raise ValueError("Scorecard belongs to a different source revision")
    if report and (
        report.provenance.commit_sha not in {None, result.source_revision}
        or report.provenance.pipeline_run_id not in {None, result.run_id}
    ):
        raise ValueError("Behavioral report belongs to a different run or source revision")
    steps = {step.name: step for step in result.steps if step.tier is not None}

    def scan_score(name: str, implementation: str) -> float | None:
        step = steps.get(name)
        if step is None:
            return None
        gate = next((g for g in scorecard.gates if g.get_policy_key() == implementation), None) if scorecard else None
        return score_100(check_score(step, gate))

    structure = steps.get("structure")
    structure_available = structure is not None and structure.status == "completed"
    valid = bool(structure_available and structure.verdict == "pass")
    security = scan_score("security", "cisco")
    quality = scan_score("quality", "skillmd-quality")
    # The DB stores summary.treatment.mean_reward, even for pairwise evaluations.
    # The evaluation gate score can instead be a pairwise win rate; do not use it.
    evaluated = steps.get("evaluate")
    completed_report = report if evaluated and evaluated.status == "completed" else None
    behavior = score_100(completed_report.summary.treatment.mean_reward) if completed_report else None
    values = [
        ("valid-skill-structure", valid, "structure", "boolean"),
        ("basic-security-validation", security, "security_scan_score_100", "score_100"),
        ("content-quality-review", quality, "quality_scan_score_100", "score_100"),
        ("advanced-security-validation", security, "security_scan_score_100", "score_100"),
        # No separate instruction evaluator exists: this is the quality scan,
        # evaluated against the instruction check's own threshold in Compass.
        ("instruction-quality", quality, "quality_scan_score_100", "score_100"),
        ("enterprise-behavioral-evaluation", behavior, "behavior_score_100", "score_100"),
    ]
    observations = {}
    timestamp = (scorecard.created_at if scorecard else result.completed_at or result.started_at).isoformat()
    for check_id, value, source, value_type in values:
        data = {
            "schema_version": "1.0",
            "check_id": check_id,
            "value": value,
            "value_type": value_type,
            "available": structure_available if check_id == "valid-skill-structure" else value is not None,
            "source": source,
            "run_id": result.run_id,
            "source_revision": result.source_revision,
            "evaluated_at": timestamp,
        }
        observations[check_id] = data
    return observations


def _additional_scorecard_facts(
    result: RunResult, report: AnalysisResult | None, provenance: dict[str, Any]
) -> dict[str, dict[str, Any]]:
    """Project additional Compass observations without expanding the signed score contract."""
    steps = {step.name: step for step in result.steps if step.tier is not None}
    quality = steps.get("quality")
    advanced_findings, suppression_count = _quality_findings(
        quality, "skillmd-security-scan.json", set(SECURITY_RULES)
    ) or ([], None)
    advanced, breakdown = score_scan_findings(advanced_findings, evidence_complete=suppression_count is not None)
    scanner_suppressions = {"skillmd-security-scan": suppression_count}
    values = [("skillmd-security-scan", score_100(advanced), "harness-eval/skillmd-security", "score_100")]
    evaluated = steps.get("evaluate")
    completed_report = report if evaluated and evaluated.status == "completed" else None
    structure = steps.get("structure")
    structure_observations = (
        structure.details.get("details", {}).get("observations", {})
        if structure and structure.status == "completed"
        else {}
    )
    for check in ("allowed-tools-declared", "skill-license-declared", "context-cost-within-budget"):
        values.append((check, structure_observations.get(check, {}).get("value"), "SKILL.md", "boolean"))

    security_step = steps.get("security")
    secret_scan = None
    unicode_scan = None
    if (
        security_step
        and security_step.status == "completed"
        and "static_analyzer" in (security_step.details.get("analyzers_used") or [])
    ):
        findings = security_step.details["findings"]
        secret_scan = not any(finding.get("category") == "hardcoded_secrets" for finding in findings)
        unicode_detected = any(
            finding.get("rule_id") != "UNICODE_ANALYSIS_INCOMPLETE"
            and (
                finding.get("category") == "unicode_steganography"
                or finding.get("rule_id") in {"UNICODE_OBFUSCATED_INSTRUCTION", "HOMOGLYPH_ATTACK"}
            )
            for finding in findings
        )
        unicode_incomplete = any(finding.get("rule_id") == "UNICODE_ANALYSIS_INCOMPLETE" for finding in findings)
        if unicode_detected or not unicode_incomplete:
            unicode_scan = not unicode_detected
    values.append(("cisco-hardcoded-secret-scan", secret_scan, "cisco/static_analyzer", "boolean"))
    values.append(("cisco-hidden-unicode-scan", unicode_scan, "cisco/static_analyzer", "boolean"))

    submission = steps.get("submission")
    submission_valid = None
    case_inputs = {}
    if submission and submission.status == "completed" and submission.verdict in {"pass", "fail"}:
        submission_valid = submission.verdict == "pass"
        case_inputs = submission.details.get("case_inputs", {})
    values.append(("aeh-submission-validation", submission_valid, "aeh/submission-validation", "boolean"))
    values.append(("aeh-case-input-validation", case_inputs.get("valid"), "aeh/case-input-validation", "boolean"))

    for check, output, rules in (
        ("guardrail-override-scan", "skillmd-security-scan.json", {"security/coercive-override"}),
        ("instruction-obfuscation-scan", "skillmd-security-scan.json", {"security/obfuscation"}),
        ("host-persistence-scan", "skillmd-security-scan.json", {"security/stealth-persistence"}),
        ("skill-markdown-lint", "skillmd-quality-scan.json", {"frontmatter/format-valid", "content/broken-references"}),
    ):
        findings, suppression_count = _quality_findings(quality, output, rules) or (None, None)
        value = not findings if findings is not None else None
        values.append((check, value, "harness-eval/" + "+".join(sorted(rules)), "boolean"))
        scanner_suppressions[check] = suppression_count

    review = steps.get("skill-review")
    review_score = check_score(review, None) if review else None
    values.append(
        (
            "llm-skill-content-review",
            score_100(review_score) if review_score is not None and 0 <= review_score <= 1 else None,
            "skill-review/llm",
            "score_100",
        )
    )
    values.append(
        ("pairwise-performance-uplift", _pairwise_uplift(completed_report), "aeh/pairwise", "percentage_points")
    )

    facts = {}
    for check_id, value, source, value_type in values:
        facts[check_id] = {
            **provenance,
            **structure_observations.get(check_id, {}),
            "check_id": check_id,
            "value": value,
            "value_type": value_type,
            "available": value is not None,
            "source": source,
        }
    facts["skillmd-security-scan"]["finding_counts"] = breakdown["finding_counts"]
    for check, suppression_count in scanner_suppressions.items():
        if suppression_count is not None:
            facts[check]["scanner_suppression_count"] = suppression_count
    if "case_count" in case_inputs:
        facts["aeh-case-input-validation"]["case_count"] = case_inputs["case_count"]
    from abevalflow.validation.advanced_security import SCANNERS

    scans = security_step.details.get("advanced_scans", {}) if security_step else {}
    for scanner in SCANNERS:
        scan = scans.get(scanner, {})
        details = scan.get("details", {})
        is_skillsaw = scanner == "skillsaw"
        measurement = details.get("finding_count" if is_skillsaw else "risk_score")
        available = scan.get("status") == "completed" and measurement is not None
        if available and is_skillsaw:
            measurement = measurement > 0
        check_id = f"{scanner}-security-validation"
        facts[check_id] = {
            **provenance,
            **details,
            "check_id": check_id,
            "value_type": "boolean" if is_skillsaw else "score_100",
            "value": measurement if available else None,
            "available": available,
            "source": scanner,
            "reason": scan.get("reason", "Scanner was not run"),
        }
    return facts


def build_skill_facts(
    scorecard: Scorecard,
    result: RunResult,
    report: AnalysisResult | None,
) -> list[dict[str, Any]]:
    """Publish each known identity, including unavailable values that clear stale facts."""
    config = scorecard.policy.push_facts
    if config is None:
        return []
    values = build_scorecard_facts(scorecard, result, report)
    structure = next((s for s in result.steps if s.name == "structure"), None)
    facts = []
    for check_id, data in values.items():
        if check_id == "valid-skill-structure":
            # Retain the former standalone structure fact's fields for consumers.
            data = {**(structure.details if structure else {}), **data}
            data["check_id"] = "valid_skill_structure"
            data["passed"] = data["value"]
        facts.append({"factRef": config.fact_ref_prefix + check_id, "entityRef": config.entity_ref, "data": data})
    return facts


def build_scorecard_facts(
    scorecard: Scorecard | None, result: RunResult, report: AnalysisResult | None
) -> dict[str, dict[str, Any]]:
    """Produce all observations without a Compass URL, token, or entity configuration."""
    values = build_skill_values(scorecard, result, report)
    provenance = {
        key: values["valid-skill-structure"][key]
        for key in ("schema_version", "run_id", "source_revision", "evaluated_at")
    }
    values.update(_additional_scorecard_facts(result, report, provenance))
    return values


def compact_skill_scores(evaluations: list[dict], contract: str = SCORE_CONTRACT) -> dict:
    """Keep the measurements that Conforma reads in the bounded Tekton result.

    Null is an unavailable observation, never zero. Detailed records retain the
    exact Compass value/available fields and per-run provenance in the archive.
    """
    primary = (SCORE_CHECKS[0], SCORE_CHECKS[1], SCORE_CHECKS[2], SCORE_CHECKS[5])
    columns = SCORE_COLUMNS
    if contract == LEGACY_SCORE_CONTRACT:
        columns = columns[:-2]
    elif contract != SCORE_CONTRACT:
        raise ValueError(f"Unsupported skill score contract: {contract}")
    rows = {}
    for evaluation in evaluations:
        facts = evaluation["skill_facts"]
        values = [facts[check]["value"] if facts[check]["available"] else None for check in primary]
        if contract == SCORE_CONTRACT:
            for check, measurement in (
                ("skillsaw-security-validation", "finding_count"),
                ("skillspector-security-validation", "risk_score"),
            ):
                fact = facts[check]
                values.append(fact[measurement] if fact["available"] else None)
        rows[evaluation["skill_id"]] = values
    return {
        "score_contract": contract,
        "score_columns": list(columns),
        "skill_scores": rows,
    }
