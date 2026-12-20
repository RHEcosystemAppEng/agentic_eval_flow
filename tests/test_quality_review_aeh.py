"""Tests for AEH-aware quality review detection and advisory paths."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import Mock

import yaml

from abevalflow.llm_client import LLMResult
from abevalflow.review.submission import (
    _advisory_aeh_missing_files,
    _aeh_eval_configs_section,
    review_submission,
)


def _write_meta(submission: Path, **extra) -> None:
    data = {
        "name": "aeh-hello",
        "description": "test",
        "persona": "general",
        "version": "0.1.0",
        "cpus": 1,
        "memory_mb": 512,
        **extra,
    }
    (submission / "metadata.yaml").write_text(yaml.dump(data))


class TestAehAdvisoryMissing:
    def test_missing_cases_is_warn_pass(self, tmp_path: Path):
        sub = tmp_path / "sub"
        sub.mkdir()
        _write_meta(sub, eval_engine="aeh")
        (sub / "eval.yaml").write_text("skill: x\n")
        result = _advisory_aeh_missing_files(sub, "aeh-hello")
        assert result is not None
        assert result["passed"] is True
        assert result["recommendation"] == "warn"

    def test_complete_aeh_no_advisory(self, tmp_path: Path):
        sub = tmp_path / "sub"
        sub.mkdir()
        _write_meta(sub, eval_engine="aeh")
        (sub / "eval.yaml").write_text("skill: x\n")
        case = sub / "cases" / "case-001"
        case.mkdir(parents=True)
        (case / "input.yaml").write_text("prompt: hi\n")
        assert _advisory_aeh_missing_files(sub, "aeh-hello") is None


class TestReviewSubmissionAeh:
    def test_aeh_review_uses_aeh_prompt_and_stays_passed(self, tmp_path: Path):
        sub = tmp_path / "sub"
        sub.mkdir()
        _write_meta(sub, eval_engine="aeh")
        (sub / "eval.yaml").write_text("skill: x\njudges: []\n")
        case = sub / "cases" / "case-001"
        case.mkdir(parents=True)
        (case / "input.yaml").write_text("prompt: hi\n")

        fake = {
            "dimensions": {"coherence": {"score": 0.2, "finding": "weak"}},
            "overall_score": 0.2,
            "recommendation": "fail",
            "summary": "bad",
        }
        payload = __import__("json").dumps(fake)
        complete = Mock(
            return_value=LLMResult(
                content=payload,
                prompt_tokens=1,
                completion_tokens=1,
                total_tokens=2,
                model="test",
            ),
        )
        skill = tmp_path / "pack/skills/aeh-hello"
        skill.mkdir(parents=True)
        (skill / "SKILL.md").write_text("Actual catalog instructions")
        (case / "SKILL.md").write_text("Unrelated fixture")
        assessment = review_submission(sub, skill=skill, complete=complete)
        prompt = complete.call_args.kwargs["messages"][1]["content"]
        assert "Actual catalog instructions" in prompt
        assert "Unrelated fixture" not in prompt
        assert assessment["engine"] == "aeh"
        assert assessment["passed"] is True  # AEH advisory
        assert assessment["recommendation"] == "fail"


def test_pairwise_review_shares_resolved_config_and_preserves_changes(tmp_path):
    files = ("baseline.yaml", "with-skill.yaml")
    shared = {"judges": [{"name": "contract", "check": "check_output()" * 50}], "dataset": {"path": "cases"}}
    control = {"model": "old", **shared, "removed": True}
    treatment = {"skill": "demo", **shared, "model": "new"}
    for name, config in zip(files, (control, treatment), strict=True):
        (tmp_path / name).write_text(yaml.safe_dump(config, sort_keys=False))
    section = _aeh_eval_configs_section(tmp_path, files)
    assert section.count("check: check_output()") == 1
    assert "+skill: demo" in section and "-removed: true" in section
    assert "-model: old" in section and "+model: new" in section
    assert all(name in section for name in files)
    assert yaml.safe_load((tmp_path / files[1]).read_text()) == treatment


def test_pairwise_review_ignores_mapping_order_and_uses_shorter_rendering(tmp_path):
    files = ("baseline.yaml", "with-skill.yaml")
    (tmp_path / files[0]).write_text("a: 1\nb: 2\n")
    (tmp_path / files[1]).write_text("b: 2\na: 1\n")
    section = _aeh_eval_configs_section(tmp_path, files)
    assert "identical" in section and section.count("a: 1") == 1
    (tmp_path / files[1]).write_text("skill: demo\n")
    section = _aeh_eval_configs_section(tmp_path, files)
    assert "skill: demo" in section and "```diff" not in section
