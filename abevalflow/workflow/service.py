"""One workflow implementation for local execution and isolated container phases."""

from __future__ import annotations

import sys
import time
from datetime import UTC, datetime
from pathlib import Path

from abevalflow import package_version
from abevalflow.config.runtime import RuntimeConfig
from abevalflow.results.diagnostics import EvidenceError, exception_reason, one_line
from abevalflow.results.run import RunResult, StepResult, write_json
from abevalflow.workflow.operations import Operations
from abevalflow.workflow.planning import build_plan
from abevalflow.workflow.workspace import run_lock


def save_run(config: RuntimeConfig, result: RunResult) -> None:
    write_json(config.output / "run.json", result.model_dump(mode="json"))


def create_result(config: RuntimeConfig) -> RunResult:
    plan = build_plan(config)
    return RunResult(
        run_id=config.run_id,
        skill=config.name,
        plugin_name=config.plugin,
        source_revision=config.revision,
        evaluator_version=package_version(),
        config=plan["config"],
        requested_steps=plan["steps"],
    )


def execute_step(config: RuntimeConfig, result: RunResult, name: str, operations: Operations) -> StepResult:
    """Apply dependencies and preserve errors as evidence without losing finalization."""
    tier = 1 if name in {"structure", "security", "quality", "skill-review"} else 2
    if name in {"prepare", "report"}:
        tier = None
    context = f"[{config.plugin + '/' if config.plugin else ''}{result.skill} {result.run_id}]"
    tier_label = f"Tier {tier} " if tier else ""
    started = time.monotonic()
    prior = {s.name: s for s in result.steps}
    reason = ""
    if name != "prepare" and name != "report":
        if "prepare" not in prior or prior["prepare"].status != "completed":
            reason = "Source preparation did not complete"
        elif (
            tier == 2
            and 1 in config.tiers
            and any(required not in prior for required in ("structure", "security", "quality"))
        ):
            reason = "Tier 1 phases have not completed"
        elif name == "evaluate" and config.submission_review and "submission-review" not in prior:
            reason = "Selected submission review has not run"
        elif (
            tier == 2
            and not config.continue_on_tier1_failure
            and any(s.tier == 1 and s.blocking and (s.status == "error" or s.verdict == "fail") for s in result.steps)
        ):
            reason = "Blocking Tier 1 checks did not pass"
        elif name in {"submission-review", "evaluate"} and (
            "submission" not in prior or prior["submission"].verdict != "pass"
        ):
            reason = "Submission validation did not pass"
        elif name == "evaluate" and any(
            s.name == "submission-review" and s.blocking and (s.status == "error" or s.verdict == "fail")
            for s in result.steps
        ):
            reason = "Required submission review did not pass"
    if reason:
        step = StepResult(name=name, tier=tier, status="skipped", verdict="unavailable", reason=reason)
    else:
        print(f"{context} {tier_label}{name} started", file=sys.stderr, flush=True)
        try:
            step = operations.execute(name, result)
        except Exception as exc:
            from abevalflow.execution.cleanup import CleanupError

            blocking = name != "skill-review" and (name != "submission-review" or config.blocking_review)
            step = StepResult(
                name=name,
                tier=tier,
                status="error",
                verdict="unavailable",
                blocking=blocking,
                reason=exception_reason(exc),
                details={"error_type": type(exc).__name__, "stop_batch": isinstance(exc, CleanupError)},
            )
    result.record(step)
    save_run(config, result)
    level = f"{step.status}/{step.verdict} in {time.monotonic() - started:.1f}s"
    reason = f" — {one_line(step.reason)}" if step.reason else ""
    artifacts = [
        str(Path(path).relative_to(config.output))
        for path in step.artifacts
        if Path(path).is_relative_to(config.output)
    ]
    evidence = f" (see {', '.join(artifacts)})" if artifacts else ""
    print(f"{context} {tier_label}{name} {level}{reason}{evidence}", file=sys.stderr, flush=True)
    return step


def run(config: RuntimeConfig, *, operations: Operations | None = None) -> RunResult:
    """Execute all selected tiers and report all available evidence."""
    with run_lock(config.output, create=True):
        config.output.chmod(0o700)
        result = create_result(config)
        save_run(config, result)
        operations = operations or Operations(config)
        for name in result.requested_steps:
            execute_step(config, result, name, operations)
        result.completed_at = datetime.now(UTC)
        save_run(config, result)
        return result


def load_run(directory: Path) -> tuple[RuntimeConfig, RunResult]:
    """Restore saved non-secret inputs and resolve current credentials for an existing run."""
    from abevalflow.config.runtime import refresh_credentials

    result = RunResult.model_validate_json((directory / "run.json").read_text())
    config = RuntimeConfig.model_validate(result.config)
    if directory.resolve() != config.output.resolve():
        raise EvidenceError("Run directory does not match its manifest")
    return refresh_credentials(config), result


def phase(directory: Path, name: str, *, if_selected: bool = False) -> RunResult:
    """Execute a declared phase once; existing evidence is not silently overwritten."""
    with run_lock(directory):
        config, result = load_run(directory)
        if name not in result.requested_steps:
            if if_selected:
                return result
            raise EvidenceError(f"Phase {name} is not selected for this run")
        if any(s.name == name for s in result.steps):
            raise EvidenceError(f"Phase {name} already has evidence; start a new run to execute it again")
        execute_step(config, result, name, Operations(config))
        if name == "report" and result.evidence_complete:
            result.completed_at = datetime.now(UTC)
            save_run(config, result)
        return result
