"""Review submission services."""

from __future__ import annotations

import json
import logging
from difflib import unified_diff
from pathlib import Path

import yaml

from abevalflow.schemas import SubmissionMetadata

logger = logging.getLogger(__name__)

REVIEW_SYSTEM_PROMPT_AEH = """\
You are a senior QA engineer reviewing Agent-Eval-Harness (AEH) submissions.
You must assess the quality of a submission that consists of:
- metadata.yaml (pipeline/experiment config)
- eval.yaml (single mode) and/or eval-control.yaml + eval-treatment.yaml (pairwise)
- cases/ with input.yaml (and optional annotations.yaml)
- The selected skill’s SKILL.md

Evaluate the following dimensions and assign each a score from 0.0 to 1.0:

1. **coherence** — Do the eval configs and cases faithfully test the intended skill/behavior?
2. **coverage** — Do the cases and judges adequately verify expected outcomes?
3. **clarity** — Are prompts, judges, and thresholds clear and unambiguous?
4. **feasibility** — Can an AI agent reasonably complete the cases?
5. **robustness** — Do cases/judges cover edge cases and failure modes?
6. **specificity** — Are case prompts concrete enough?
7. **completeness** — Are required AEH fields present (dataset, judges, models, outputs)?

For each dimension, provide a brief finding (1-2 sentences).

Then provide an overall recommendation:
- "pass" — Submission is ready for evaluation (all scores >= 0.6)
- "warn" — Minor issues but can proceed (some scores 0.4-0.6)
- "fail" — Significant problems, should not proceed (any score < 0.4)

Output ONLY valid JSON with this structure:
{
  "dimensions": {
    "coherence": {"score": 0.0, "finding": "..."},
    "coverage": {"score": 0.0, "finding": "..."},
    "clarity": {"score": 0.0, "finding": "..."},
    "feasibility": {"score": 0.0, "finding": "..."},
    "robustness": {"score": 0.0, "finding": "..."},
    "specificity": {"score": 0.0, "finding": "..."},
    "completeness": {"score": 0.0, "finding": "..."}
  },
  "overall_score": 0.0,
  "recommendation": "pass|warn|fail",
  "summary": "One paragraph overall assessment"
}
"""

REVIEW_USER_TEMPLATE_AEH = """\
Review the following AEH submission.

## Skill Name
{skill_name}

## metadata.yaml
```yaml
{metadata_content}
```

## Eval configs
{eval_configs_section}

## Sample cases
{cases_section}

## Optional SKILL.md
```
{skill_content}
```

Respond with the JSON assessment.
"""


def _read_file_safe(path: Path) -> str:
    if path.is_file():
        return path.read_text()
    return "(file not present)"


def _aeh_eval_configs_section(submission_dir: Path, filenames: tuple[str, ...]) -> str:
    first, *rest = filenames
    if not rest:
        control = (submission_dir / first).read_text()
        return f"### {first}\n```yaml\n{control}\n```"

    # Validation has already resolved inheritance. Normalize mapping order so
    # shared judges and fixtures appear once even if the source keys differed.
    def normalized(name: str) -> str:
        return yaml.safe_dump(yaml.safe_load((submission_dir / name).read_text()), sort_keys=True, allow_unicode=True)

    (treatment,) = rest
    control = normalized(first)
    variant = normalized(treatment)
    diff = "".join(unified_diff(control.splitlines(True), variant.splitlines(True), first, treatment, n=1))
    base = f"### {first}\n```yaml\n{control}```"
    if not diff:
        return f"{base}\n\n{treatment} is identical to {first}."
    if len(diff) >= len(variant):
        return f"{base}\n\n### {treatment}\n```yaml\n{variant}```"
    return f"{base}\n\n### {treatment} (changes from {first}, all other fields unchanged)\n```diff\n{diff}```"


def _aeh_cases_section(submission_dir: Path, max_cases: int = 3) -> str:
    cases_dir = submission_dir / "cases"
    if not cases_dir.is_dir():
        return "(cases/ not present)"
    case_dirs = sorted(d for d in cases_dir.iterdir() if d.is_dir())[:max_cases]
    if not case_dirs:
        return "(cases/ is empty)"
    parts: list[str] = []
    for case_dir in case_dirs:
        input_path = case_dir / "input.yaml"
        ann_path = case_dir / "annotations.yaml"
        block = f"### {case_dir.name}\n"
        block += f"**input.yaml**\n```yaml\n{_read_file_safe(input_path)}\n```\n"
        if ann_path.is_file():
            block += f"**annotations.yaml**\n```yaml\n{ann_path.read_text()}\n```\n"
        parts.append(block)
    return "\n".join(parts)


def _advisory_aeh_missing_files(
    submission_dir: Path, skill_name: str, filenames: tuple[str, ...] = ("eval.yaml",)
) -> dict | None:
    """Return a warn/pass assessment when required AEH files are missing."""
    has_eval = all((submission_dir / name).is_file() for name in filenames)
    has_meta = (submission_dir / "metadata.yaml").is_file()
    has_cases = (submission_dir / "cases").is_dir() and any((submission_dir / "cases").iterdir())
    if has_eval and has_meta and has_cases:
        return None
    missing = []
    if not has_meta:
        missing.append("metadata.yaml")
    if not has_eval:
        missing.append("eval.yaml or eval-control/treatment.yaml")
    if not has_cases:
        missing.append("cases/")
    return {
        "dimensions": {},
        "overall_score": 0.5,
        "recommendation": "warn",
        "summary": (
            f"AEH submission '{skill_name}' is missing required files for a full "
            f"quality review: {', '.join(missing)}. Proceeding with advisory warn."
        ),
        "passed": True,
        "engine": "aeh",
    }


def _normalize_assessment(assessment: dict) -> dict:
    if "overall_score" not in assessment:
        dims = assessment.get("dimensions", {})
        scores = [d.get("score", 0.0) for d in dims.values() if isinstance(d, dict)]
        if not scores:
            raise ValueError("Review returned neither an overall score nor dimension scores")
        assessment["overall_score"] = sum(scores) / len(scores)

    if "recommendation" not in assessment:
        score = assessment["overall_score"]
        if score >= 0.6:
            assessment["recommendation"] = "pass"
        elif score >= 0.4:
            assessment["recommendation"] = "warn"
        else:
            assessment["recommendation"] = "fail"

    assessment["engine"] = "aeh"
    assessment["passed"] = True  # Advisory until the workflow applies the quality policy.
    return assessment


def parse_review_response(content: str) -> dict:
    """Read an assessment object, including one surrounded by Markdown or prose."""
    try:
        assessment = json.loads(content)
    except json.JSONDecodeError as exc:
        start = content.find("{")
        if start < 0:
            raise ValueError("LLM review response is not valid JSON") from exc
        try:
            assessment, _ = json.JSONDecoder().raw_decode(content, start)
        except json.JSONDecodeError as wrapped:
            raise ValueError("LLM review response is not valid JSON") from wrapped
    if not isinstance(assessment, dict):
        raise ValueError("LLM review response must be a JSON object")
    return assessment


def review_submission(
    submission_dir: Path, *, skill: Path, complete, metadata: SubmissionMetadata | None = None
) -> dict:
    """Run AI quality review and return the structured assessment."""
    if metadata is None:
        from abevalflow.config.runtime import load_metadata

        metadata = load_metadata(submission_dir)
    filenames = metadata.evaluation_files
    advisory = _advisory_aeh_missing_files(submission_dir, metadata.name, filenames)
    if advisory is not None:
        return advisory
    user_prompt = REVIEW_USER_TEMPLATE_AEH.format(
        skill_name=metadata.name,
        metadata_content=yaml.safe_dump(metadata.model_dump(mode="json", exclude_unset=True)),
        eval_configs_section=_aeh_eval_configs_section(submission_dir, filenames),
        cases_section=_aeh_cases_section(submission_dir),
        skill_content=(skill / "SKILL.md").read_text(),
    )

    llm_result = complete(
        messages=[
            {"role": "system", "content": REVIEW_SYSTEM_PROMPT_AEH},
            {"role": "user", "content": user_prompt},
        ],
        temperature=0.2,
    )
    assessment = _normalize_assessment(parse_review_response(llm_result.content))
    assessment["token_usage"] = {
        "prompt_tokens": llm_result.prompt_tokens,
        "completion_tokens": llm_result.completion_tokens,
        "total_tokens": llm_result.total_tokens,
        "model": llm_result.model,
    }

    return assessment
