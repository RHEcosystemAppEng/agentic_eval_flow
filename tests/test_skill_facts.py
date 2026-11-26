"""Compass values agree with persisted scorecards, including pairwise runs."""

import json
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
import yaml
from sqlalchemy import create_engine, text

from abevalflow.certification import compute_certification
from abevalflow.persistence.service import publish
from abevalflow.report import AnalysisResult
from abevalflow.results.run import write_json
from abevalflow.schemas import PushFactsConfig
from abevalflow.scorecard import Scorecard
from abevalflow.scorecard_values import score_100
from abevalflow.skill_facts import build_skill_facts
from abevalflow.skill_structure import validate_skill_structure
from abevalflow.validation.quality import RULES


def inputs(config):
    reports = config.output / "reports"
    card = Scorecard.model_validate_json((reports / "scorecard.json").read_text())
    card.policy.push_facts = PushFactsConfig(
        endpoint="https://compass.example/api/soundcheck/facts/",
        entity_ref="airesource:ai5-marketplace/demo",
        fact_ref_prefix="ai5-marketplace:default/",
        bearer_token="test-token",
    )
    report = AnalysisResult.model_validate_json((reports / "report.json").read_text())
    return card, report


def test_publication_matches_database_scores_and_not_pairwise_gate(pipeline_evidence):
    config, result, url = pipeline_evidence
    card, _ = inputs(config)
    card.gates[0].score = 0.7355
    card.gates[1].score = 0.75655
    card.certification = compute_certification(gates=card.gates)
    write_json(config.output / "reports/scorecard.json", card.model_dump(mode="json"))
    config.persist = ("compass", "postgres")
    config = type(config).model_validate(config.model_dump() | {"database_url": url})
    response = MagicMock()
    response.__enter__.return_value.status = 200
    with patch("abevalflow.compass_facts.urllib.request.urlopen", return_value=response) as request:
        outcomes = publish(config, result)
    assert all(s.status == "completed" for s in outcomes)
    facts = [json.loads(call.args[0].data)["facts"][0] for call in request.call_args_list]
    assert all(json.loads(call.args[0].data)["cache"] is True for call in request.call_args_list)
    by_id = {f["factRef"].split("/")[-1]: f for f in facts}
    with create_engine(url).connect() as conn:
        row = conn.execute(text("SELECT * FROM latest_skill_scorecards")).mappings().one()
    expected = {
        "basic-security-validation": row["security_scan_score_100"],
        "advanced-security-validation": row["security_scan_score_100"],
        "content-quality-review": row["quality_scan_score_100"],
        "instruction-quality": row["quality_scan_score_100"],
        "enterprise-behavioral-evaluation": row["behavior_score_100"],
    }
    for check_id, value in expected.items():
        data = by_id[check_id]["data"]
        assert data["value"] == float(value)
        assert data["available"] is True
        assert data["run_id"] == result.run_id
        assert data["source_revision"] == result.source_revision
    assert by_id["enterprise-behavioral-evaluation"]["data"]["value"] == 90
    assert row["pairwise_win_rate_pct"] == 50
    structure = by_id["valid-skill-structure"]["data"]
    assert structure["value"] is True
    assert sum(f["factRef"].endswith("/valid-skill-structure") for f in facts) == 1
    saved = json.loads((config.output / "reports/scorecard.json").read_text())
    assert len(saved["skill_fact_push_results"]) == 22
    assert all(r["success"] for r in saved["skill_fact_push_results"])
    assert len(saved["certification_fact_push_results"]) == 4


def test_missing_evidence_clears_values_instead_of_reusing_old_scores(pipeline_evidence):
    config, result, _ = pipeline_evidence
    card, _ = inputs(config)
    result.steps = []
    facts = build_skill_facts(card, result, None)
    assert len(facts) == 22
    assert facts[0]["data"]["value"] is False
    assert all(f["data"]["value"] is None for f in facts[1:])
    assert all(f["data"]["available"] is False for f in facts)


def test_scan_failure_is_a_score_but_unavailable_scan_is_null(pipeline_evidence):
    config, result, _ = pipeline_evidence
    card, report = inputs(config)
    facts = build_skill_facts(card, result, report)
    assert facts[1]["data"]["value"] == 0
    assert facts[1]["data"]["available"] is True
    card.gates[0].details["scoring_unavailable"] = True
    facts = build_skill_facts(card, result, report)
    assert facts[1]["data"]["value"] is None
    assert facts[3]["data"]["value"] is None


def test_other_skill_report_is_rejected(pipeline_evidence):
    config, result, _ = pipeline_evidence
    card, report = inputs(config)
    report.submission_name = "another-skill"
    with pytest.raises(ValueError, match="different skill"):
        build_skill_facts(card, result, report)


def test_compass_rule_refs_and_paths_resolve_against_published_facts(pipeline_evidence):
    config, result, _ = pipeline_evidence
    card, report = inputs(config)
    facts = {fact["factRef"]: fact["data"] for fact in build_skill_facts(card, result, report)}
    path = Path(__file__).parents[1] / "Docs/examples/compass-skill-checks.yaml"
    checks = yaml.safe_load(path.read_text())["checks"]
    assert {check["id"] for check in checks} <= {ref.split("/")[-1] for ref in facts}
    for check in checks:
        available, value = check["rule"]["all"]
        assert available["path"] == "$.available"
        assert available["operator"] == "equal" and available["value"] is True
        assert available["factRef"] == value["factRef"]
        assert value["path"] == "$.value"
        data = facts[value["factRef"]]
        if check["id"] == "valid-skill-structure":
            assert type(data["value"]) is bool
            assert value["operator"] == "equal" and value["value"] is True
        else:
            assert type(data["value"]) is float
            assert value["operator"] == "greaterThanInclusive"
            assert 0 < value["value"] <= 100


@pytest.mark.parametrize("value, expected", [(0, 0), (1, 100), (0.7345, 73.5), (None, None)])
def test_numeric_rounding_matches_database_convention(value, expected):
    assert score_100(value) == expected


def test_skill_fact_failure_fails_publication(pipeline_evidence):
    config, result, _ = pipeline_evidence
    card, _ = inputs(config)
    write_json(config.output / "reports/scorecard.json", card.model_dump(mode="json"))
    config.persist = ("compass",)

    def respond(request, **kwargs):
        response = MagicMock()
        fact = json.loads(request.data)["facts"][0]
        response.__enter__.return_value.status = 503 if fact["factRef"].endswith("/instruction-quality") else 200
        return response

    with patch("abevalflow.compass_facts.urllib.request.urlopen", side_effect=respond):
        outcomes = publish(config, result)
    assert outcomes[0].status == "error"
    saved = json.loads((config.output / "reports/scorecard.json").read_text())
    assert len(saved["skill_fact_push_results"]) == 22
    assert next(r for r in saved["skill_fact_push_results"] if r["level"] == "instruction-quality")["success"] is False
    assert "instruction-quality" in outcomes[0].reason


def test_scorecard_facts_use_specific_tier1_evidence(pipeline_evidence):
    config, result, _ = pipeline_evidence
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
        return {fact["factRef"].rsplit("/", 1)[-1]: fact["data"] for fact in build_skill_facts(card, result, report)}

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
    config, result, _ = pipeline_evidence
    card, report = inputs(config)
    report.trials["treatment"] = report.trials["treatment"][:1]
    report.trials["control"] = report.trials["control"][:1]
    report.trials["treatment"][0].reward = 0
    report.summary.uplift = -1.0

    def uplift():
        return next(
            f["data"]
            for f in build_skill_facts(card, result, report)
            if f["factRef"].endswith("/pairwise-performance-uplift")
        )

    assert uplift()["value"] == -100.0
    report.trials["control"][0].trial_name = "different-case"
    assert uplift()["available"] is False
