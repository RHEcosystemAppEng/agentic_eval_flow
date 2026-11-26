import json
import subprocess

import pytest

from abevalflow.results.run import RunResult, StepResult
from abevalflow.skill_facts import build_scorecard_facts
from abevalflow.validation.advanced_security import SKILLSAW_RULES, scan_skill


@pytest.mark.parametrize(
    ("scanner", "outcome", "expected"),
    [
        ("skillsaw", "clean", False),
        ("skillsaw", "finding", True),
        ("skillsaw", "no-rules", None),
        ("skillspector", "clean", 0),
        ("skillspector", "caution", 36),
        ("skillspector", "finding", 77),
        ("skillspector", "partial", None),
        ("skillspector", "timeout", None),
    ],
)
def test_scanner_result_becomes_an_independent_fact(monkeypatch, tmp_path, scanner, outcome, expected):
    skill = tmp_path / "demo"
    skill.mkdir()
    if scanner == "skillsaw":
        report = {
            "version": "0.23.0",
            "stats": {"skills": [str(skill)], "rules_run": [] if outcome == "no-rules" else SKILLSAW_RULES},
            "violations": [
                {"rule_id": SKILLSAW_RULES[0], "severity": "error"},
                {"rule_id": SKILLSAW_RULES[1], "severity": "warning"},
                {"rule_id": "agentskill-valid", "severity": "error"},
            ]
            if outcome == "finding"
            else [],
        }
    else:
        report = {
            "skill": {"source": str(skill)},
            "execution_successful": True,
            "metadata": {"llm_requested": False, "skillspector_version": "2.13.7"},
            "analysis_completeness": {"is_complete": outcome != "partial", "coverage_percent": 100},
            "risk_assessment": {
                "recommendation": {"finding": "DO_NOT_INSTALL", "caution": "CAUTION"}.get(outcome, "SAFE"),
                "score": expected if expected is not None else 0,
                "severity": {"finding": "CRITICAL", "caution": "MEDIUM"}.get(outcome, "LOW"),
            },
            "issues": [{"severity": "HIGH"}, {"severity": "MEDIUM"}, {"severity": "HIGH"}]
            if outcome == "finding"
            else [],
            "suppressed": [{"severity": "CRITICAL"}] if outcome == "finding" else [],
            "suppressed_count": int(outcome == "finding"),
        }

    def run(command, *, stdout, **kwargs):
        assert str(skill) == command[-1]
        assert "COMPASS_API_TOKEN" not in kwargs["env"]
        if outcome == "timeout":
            raise subprocess.TimeoutExpired(command, 1)
        json.dump(report, stdout)
        return subprocess.CompletedProcess(command, int(outcome in {"finding", "partial"}))

    monkeypatch.setattr(subprocess, "run", run)
    scan = scan_skill(scanner, skill, tmp_path / "reports", 1)
    run_result = RunResult(
        run_id="demo",
        skill="demo",
        evaluator_version="test",
        source_revision="a" * 40,
        steps=[
            StepResult(
                name="security",
                tier=1,
                details={"advanced_scans": {scanner: scan.model_dump(exclude={"verdict", "blocking"})}},
            ),
        ],
    )
    fact = build_scorecard_facts(None, run_result, None)[f"{scanner}-security-validation"]
    assert fact["available"] is (expected is not None)
    assert fact["value"] == expected and type(fact["value"]) is type(expected)
    if expected is not None:
        assert scan.status == "completed"
        if scanner == "skillsaw":
            assert fact["finding_count"] == (2 if outcome == "finding" else 0)
            assert fact["severity"] == ("error" if outcome == "finding" else None)
            assert fact["severity_counts"] == ({"error": 1, "warning": 1} if outcome == "finding" else {})
        else:
            assert fact["recommendation"] == report["risk_assessment"]["recommendation"]
            assert fact["risk_severity"] == report["risk_assessment"]["severity"].lower()
            assert fact["finding_count"] == len(report["issues"])
            assert fact["severity"] == ("high" if outcome == "finding" else None)
            assert fact["severity_counts"] == ({"high": 2, "medium": 1} if outcome == "finding" else {})
            assert fact["scanner_suppression_count"] == report["suppressed_count"]
    assert fact["reason"] == scan.reason
    assert scan.blocking is False
