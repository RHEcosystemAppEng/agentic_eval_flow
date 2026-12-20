"""Review decisions in the actual workflow and persisted scorecards."""

import json
from unittest.mock import patch

import pytest

from abevalflow.config.runtime import resolve_config
from abevalflow.gates.base import step_gate
from abevalflow.results.diagnostics import EvidenceError
from abevalflow.schemas import GatePolicy, GatePolicyItem
from abevalflow.workflow.operations import Operations
from abevalflow.workflow.service import create_result


@pytest.mark.parametrize(
    "mode,recommendation,score,threshold,verdict",
    [
        ("block", "fail", 0.8, 0.6, "pass"),
        ("block", "warn", 0.55, None, "fail"),
        ("block", "pass", 0.5, 0.6, "fail"),
        ("block", "pass", 0.6, None, "pass"),
        ("block", "fail", 0.0, 0.0, "pass"),
        ("warn", "warn", 0.5, 0.6, "warn"),
        ("warn", "fail", 0.9, 0.6, "fail"),
        ("disabled", "pass", 0.8, 0.6, "pass"),
    ],
)
def test_review_policy_uses_assessment_without_rereading_artifact(
    catalog, mode, recommendation, score, threshold, verdict
):
    config = resolve_config(catalog, {})
    policy = GatePolicy(gates={"quality": GatePolicyItem(mode=mode, threshold=threshold)})
    config.metadata.gate_policy = policy
    ops = Operations(config)
    with patch("abevalflow.review.service.ReviewService") as service:
        service.return_value.review_submission.return_value = {"overall_score": score, "recommendation": recommendation}
        step = ops.submission_review(create_result(config))
        service.return_value.review_submission.assert_called_once_with(ops.submission, ops.skill)
    gate = step_gate(step, policy)
    assert step.verdict == verdict
    assert step.blocking == (mode == "block")
    assert gate.mode == mode
    assert gate.passed == (verdict != "fail")
    assert gate.policy_key == "llm-review"
    assert gate.score == score
    saved = json.loads((ops.reports / "_ai_review.json").read_text())
    assert saved["recommendation"] == recommendation
    if step.blocking:
        assert saved["passed"] == gate.passed


@pytest.mark.parametrize("score", [None, False, -0.01, 1.01, float("nan"), "0.5"])
def test_blocking_review_requires_valid_score(catalog, score):
    config = resolve_config(catalog, {})
    config.metadata.gate_policy = GatePolicy(default_mode="block")
    ops = Operations(config)
    with pytest.raises(EvidenceError, match="score"):
        ops._record_review("submission-review", {"overall_score": score, "recommendation": "pass"})
