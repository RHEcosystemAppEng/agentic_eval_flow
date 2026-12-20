"""Compass values agree with persisted scorecards, including pairwise runs."""

from pathlib import Path

import pytest
import yaml

from abevalflow.certification import compute_certification
from abevalflow.report import AnalysisResult
from abevalflow.results.run import write_json
from abevalflow.scorecard import Scorecard
from abevalflow.scorecard_values import score_100
from abevalflow.skill_facts import build_scorecard_facts
from abevalflow.skill_structure import validate_skill_structure
from abevalflow.validation.quality import RULES


def inputs(config):
    reports = config.output / "reports"
    card = Scorecard.model_validate_json((reports / "scorecard.json").read_text())
    report = AnalysisResult.model_validate_json((reports / "report.json").read_text())
    return card, report


def test_evidence_matches_scorecard_and_not_pairwise_gate(pipeline_evidence):
    config, result = pipeline_evidence
    card, report = inputs(config)
    card.gates[0].score = 0.7355
    card.gates[1].score = 0.75655
    card.certification = compute_certification(gates=card.gates)
    write_json(config.output / "reports/scorecard.json", card.model_dump(mode="json"))
    facts = build_scorecard_facts(card, result, report)
    by_id = facts
    expected = {
        "basic-security-validation": 73.6,
        "advanced-security-validation": 73.6,
        "content-quality-review": 75.7,
        "instruction-quality": 75.7,
        "enterprise-behavioral-evaluation": 90,
    }
    for check_id, value in expected.items():
        data = by_id[check_id]
        assert data["value"] == float(value)
        assert data["available"] is True
        assert data["run_id"] == result.run_id
        assert data["source_revision"] == result.source_revision
    assert by_id["enterprise-behavioral-evaluation"]["value"] == 90
    structure = by_id["valid-skill-structure"]
    assert structure["value"] is True
    assert "valid-skill-structure" in facts


def test_missing_evidence_clears_values_instead_of_reusing_old_scores(pipeline_evidence):
    config, result = pipeline_evidence
    card, _ = inputs(config)
    result.steps = []
    facts = build_scorecard_facts(card, result, None)
    assert set(facts) == {
        "advanced-security-validation",
        "aeh-case-input-validation",
        "aeh-submission-validation",
        "allowed-tools-declared",
        "basic-security-validation",
        "cisco-hardcoded-secret-scan",
        "cisco-hidden-unicode-scan",
        "content-quality-review",
        "context-cost-within-budget",
        "enterprise-behavioral-evaluation",
        "guardrail-override-scan",
        "host-persistence-scan",
        "instruction-obfuscation-scan",
        "instruction-quality",
        "llm-skill-content-review",
        "pairwise-performance-uplift",
        "skill-license-declared",
        "skill-markdown-lint",
        "skillmd-security-scan",
        "skillsaw-security-validation",
        "skillspector-security-validation",
        "valid-skill-structure",
    }
    assert facts["valid-skill-structure"]["value"] is False
    assert all(f["value"] is None for k, f in facts.items() if k != "valid-skill-structure")
    assert all(f["available"] is False for f in facts.values())


def test_scan_failure_is_a_score_but_unavailable_scan_is_null(pipeline_evidence):
    config, result = pipeline_evidence
    card, report = inputs(config)
    facts = build_scorecard_facts(card, result, report)
    assert facts["basic-security-validation"]["value"] == 0
    assert facts["basic-security-validation"]["available"] is True
    card.gates[0].details["scoring_unavailable"] = True
    facts = build_scorecard_facts(card, result, report)
    assert facts["basic-security-validation"]["value"] is None
    assert facts["advanced-security-validation"]["value"] is None


def test_other_skill_report_is_rejected(pipeline_evidence):
    config, result = pipeline_evidence
    card, report = inputs(config)
    report.submission_name = "another-skill"
    with pytest.raises(ValueError, match="different skill"):
        build_scorecard_facts(card, result, report)


def test_compass_rule_refs_and_paths_resolve_against_published_facts(pipeline_evidence):
    config, result = pipeline_evidence
    card, report = inputs(config)
    facts = build_scorecard_facts(card, result, report)
    path = Path(__file__).parents[1] / "Docs/examples/compass-skill-checks.yaml"
    checks = yaml.safe_load(path.read_text())["checks"]
    assert {check["id"] for check in checks} <= {ref.split("/")[-1] for ref in facts}
    for check in checks:
        available, value = check["rule"]["all"]
        assert available["path"] == "$.available"
        assert available["operator"] == "equal" and available["value"] is True
        assert available["factRef"] == value["factRef"]
        assert value["path"] == "$.value"
        data = facts[value["factRef"].rsplit("/", 1)[1]]
        if check["id"] == "valid-skill-structure":
            assert type(data["value"]) is bool
            assert value["operator"] == "equal" and value["value"] is True
        else:
            assert type(data["value"]) is float
            assert value["operator"] == "greaterThanInclusive"
            assert 0 < value["value"] <= 100


@pytest.mark.parametrize("value, expected", [(0, 0), (1, 100), (0.7345, 73.5), (None, None)])
def test_numeric_rounding_rounds_half_up(value, expected):
    assert score_100(value) == expected


def test_scorecard_facts_use_specific_tier1_evidence(pipeline_evidence):
    config, result = pipeline_evidence
    card, report = inputs(config)
    steps = {step.name: step for step in result.steps}
    steps["structure"].details = validate_skill_structure(config.skill).model_dump(mode="json")
    steps["security"].details = {
        "analyzers_used": ["static_analyzer"],
        "findings": [
            {"category": "hardcoded_secrets", "severity": "critical"},
            {"rule_id": "HOMOGLYPH_ATTACK", "severity": "high"},
        ],
    }
    steps["submission"].verdict = "fail"
    steps["submission"].details = {"case_inputs": {"valid": True, "case_count": 2}}
    metadata = {"scanner": "harness-eval", "rules_checked": list(RULES), "suppression_count": 0}
    steps["quality"].details = {
        "scanner_metadata": {name: metadata for name in ("skillmd-security-scan.json", "skillmd-quality-scan.json")},
        "findings": [
            {"rule_id": "security/coercive-override", "severity": "high"},
            {"rule_id": "security/obfuscation", "severity": "info"},
            {"rule_id": "content/token-budget", "severity": "medium"},
        ],
    }

    def observations():
        return build_scorecard_facts(card, result, report)

    facts = observations()
    assert facts["basic-security-validation"]["value"] == facts["advanced-security-validation"]["value"] == 0
    assert facts["skillmd-security-scan"]["value"] == 70
    assert facts["guardrail-override-scan"]["value"] is False
    assert facts["instruction-obfuscation-scan"]["value"] is True
    assert facts["skill-markdown-lint"]["value"] is True
    assert facts["cisco-hardcoded-secret-scan"]["value"] is False
    assert facts["cisco-hidden-unicode-scan"]["value"] is False
    assert facts["aeh-submission-validation"]["value"] is False
    assert facts["aeh-case-input-validation"]["value"] is True
    assert facts["aeh-case-input-validation"]["case_count"] == 2
    assert facts["allowed-tools-declared"]["value"] is False
    assert facts["skill-license-declared"]["value"] is True
    assert facts["context-cost-within-budget"]["value"] is True
    assert facts["context-cost-within-budget"]["metadata_budget"] == 100
    assert facts["pairwise-performance-uplift"]["available"] is False
    assert facts["skillmd-security-scan"]["scanner_suppression_count"] == 0

    metadata["suppression_count"] = 1
    facts = observations()
    assert facts["skillmd-security-scan"]["value"] == 70
    assert facts["skillmd-security-scan"]["scanner_suppression_count"] == 1
    assert facts["guardrail-override-scan"]["value"] is False
    assert facts["guardrail-override-scan"]["scanner_suppression_count"] == 1
    assert facts["skill-markdown-lint"]["scanner_suppression_count"] == 1

    steps["quality"].details["findings"] = [
        finding
        for finding in steps["quality"].details["findings"]
        if finding["rule_id"] != "security/coercive-override"
    ]
    facts = observations()
    assert facts["skillmd-security-scan"]["value"] == 100
    assert facts["guardrail-override-scan"]["value"] is True

    metadata["rules_checked"].remove("security/coercive-override")
    facts = observations()
    assert facts["skillmd-security-scan"]["available"] is False
    assert facts["guardrail-override-scan"]["available"] is False
    assert facts["instruction-obfuscation-scan"]["value"] is True
    steps["security"].details["findings"] = [{"rule_id": "UNICODE_ANALYSIS_INCOMPLETE", "severity": "medium"}]
    assert observations()["cisco-hidden-unicode-scan"]["available"] is False


def test_pairwise_uplift_requires_scored_matching_cases(pipeline_evidence):
    config, result = pipeline_evidence
    card, report = inputs(config)
    report.trials["treatment"] = report.trials["treatment"][:1]
    report.trials["control"] = report.trials["control"][:1]
    report.trials["treatment"][0].reward = 0
    report.summary.uplift = -1.0

    def uplift():
        return build_scorecard_facts(card, result, report)["pairwise-performance-uplift"]

    assert uplift()["value"] == -100.0
    report.mode = "single"
    assert uplift()["available"] is False
    report.mode = "pairwise"
    submission = next(s for s in result.steps if s.name == "submission")
    submission.details["case_inputs"] = {"valid": True, "case_count": 2}
    assert uplift()["available"] is False  # Both arms lost the same case.
    submission.details["case_inputs"]["case_count"] = 1
    assert uplift()["available"] is True
    report.trials["control"][0].trial_name = "different-case"
    assert uplift()["available"] is False
