"""Operations shared by combined runs and independently invoked container phases."""

from __future__ import annotations

import json
from pathlib import Path

import yaml

from abevalflow.config.runtime import RuntimeConfig
from abevalflow.results.run import RunResult, StepResult, write_json


class Operations:
    """Run isolated operations using explicit configuration and a shared artifact layout."""

    def __init__(self, config: RuntimeConfig):
        from abevalflow.workflow.workspace import staged_source_root

        self.config = config
        self.reports = config.output / "reports"
        self.source = staged_source_root(config)
        self.skill = self.source / config.skill.relative_to(config.source)
        self.submission = self.source / config.submission.relative_to(config.source) if config.submission else None

    def execute(self, name: str, result: RunResult) -> StepResult:
        operation = getattr(self, "validate_submission" if name == "submission" else name.replace("-", "_"))
        return operation(result)

    def prepare(self, result: RunResult) -> StepResult:
        from abevalflow.workflow.workspace import stage_source

        digest = stage_source(self.config)
        return StepResult(name="prepare", details={"source_digest": digest})

    def structure(self, result: RunResult) -> StepResult:
        from abevalflow.skill_structure import validate_skill_structure

        check = validate_skill_structure(self.skill)
        path = self.reports / "skill-structure-validation.json"
        write_json(path, check.model_dump(mode="json"))
        return StepResult(
            name="structure",
            tier=1,
            verdict="pass" if check.passed else "fail",
            reason="; ".join(check.details["errors"]) or check.message,
            artifacts=[str(path)],
            details=check.model_dump(mode="json"),
        )

    def security(self, result: RunResult) -> StepResult:
        import sys

        from abevalflow.validation.advanced_security import SCANNERS, scan_skill
        from abevalflow.validation.scanners import execute_scanner, scanner_command

        output = self.reports / "security-scan.json"
        step = execute_scanner(
            "security",
            scanner_command(
                self.config,
                "security",
                [
                    self.config.security_command,
                    "scan",
                    str(self.skill),
                    "--format",
                    "json",
                    "--format",
                    "sarif",
                    "--output-json",
                    str(output),
                    "--output-sarif",
                    str(self.reports / "security-scan.sarif"),
                    "--lenient",
                    "--fail-on-severity",
                    "high",
                ],
            ),
            [output],
            self.reports / "security.log",
            self.config.command_timeout,
        )
        advanced_scans = {}
        for scanner in SCANNERS:
            scan = scan_skill(scanner, self.skill, self.reports, self.config.command_timeout)
            advanced_scans[scanner] = scan.model_dump(mode="json", exclude={"verdict", "blocking"})
            step.artifacts.extend(scan.artifacts)
            print(f"[{self.skill.name}] {scanner} {scan.status} — {scan.reason}", file=sys.stderr)
        step.details["advanced_scans"] = advanced_scans
        return step

    def quality(self, result: RunResult) -> StepResult:
        from abevalflow.validation.scanners import execute_scanner, scanner_command

        outputs = [self.reports / "skillmd-quality-scan.json", self.reports / "skillmd-security-scan.json"]
        if self.config.quality_command == "harness-eval":
            # The v8 engine replaces skill-submission-scan. Keep its report
            # contract through our adapter and provide the actual plugin root.
            project_root = self.skill.parents[1] if self.skill.parent.name == "skills" else self.source
            command = [
                "python3",
                "-m",
                "abevalflow.validation.quality",
                str(self.skill),
                "--project-root",
                str(project_root),
            ]
        else:
            # Preserve the established external-scanner override interface.
            command = [self.config.quality_command, "skill-submission-scan", str(self.skill)]
        command += ["--output-quality", str(outputs[0]), "--output-security", str(outputs[1])]
        return execute_scanner(
            "quality",
            scanner_command(
                self.config,
                "quality",
                command,
            ),
            outputs,
            self.reports / "quality.log",
            self.config.command_timeout,
        )

    def validate_submission(self, result: RunResult) -> StepResult:
        from abevalflow.validation.submission import validate_submission_report

        validation = validate_submission_report(
            self.submission,
            self.config.metadata,
            aeh_root=self.config.aeh_root,
            aeh_python=self.config.aeh_python,
        )
        errors = validation.errors
        if not errors:
            # Only flatten the private staged copy. Every later phase (including
            # a resumed one) reads the same AEH-resolved settings.
            for path, data in validation.profiles.items():
                path.write_text(yaml.safe_dump(data, sort_keys=False, allow_unicode=True))
        case_inputs = {"valid": not validation.case_errors, "case_count": validation.case_count}
        path = self.reports / "validation.json"
        write_json(path, {"valid": not errors, "errors": errors, "case_inputs": case_inputs})
        return StepResult(
            name="submission",
            tier=2,
            verdict="fail" if errors else "pass",
            reason="; ".join(errors),
            artifacts=[str(path)],
            details={"case_inputs": case_inputs},
        )

    def submission_review(self, result: RunResult) -> StepResult:
        from abevalflow.review.service import ReviewService

        assessment = ReviewService(self.config).review_submission(self.submission, self.skill)
        return self._record_review("submission-review", assessment)

    def skill_review(self, result: RunResult) -> StepResult:
        from abevalflow.review.service import ReviewService

        assessment = ReviewService(self.config).review_skill(self.skill)
        return self._record_review("skill-review", assessment)

    def _record_review(self, name: str, assessment: dict) -> StepResult:
        from abevalflow.results.diagnostics import EvidenceError

        submission = name == "submission-review"
        blocking = submission and self.config.blocking_review
        verdict = assessment["recommendation"]
        reason = f"Review recommended {verdict}"
        score = assessment.get("overall_score")
        if score is not None and (type(score) not in (float, int) or not 0 <= score <= 1):
            raise EvidenceError("Review score must be a number between 0 and 1")
        if blocking:
            if score is None:
                raise EvidenceError("Blocking review requires an overall score")
            threshold = self.config.gate_policy.get_gate_policy("quality").threshold
            threshold = 0.6 if threshold is None else threshold
            assessment["passed"] = score >= threshold
            verdict = "pass" if assessment["passed"] else "fail"
            reason += f". Score {score:.2f} (required {threshold:.2f})"
        path = self.reports / ("_ai_review.json" if submission else "skill-review.json")
        write_json(path, assessment)
        return StepResult(
            name=name,
            tier=2 if submission else 1,
            blocking=blocking,
            verdict=verdict,
            reason=reason,
            artifacts=[str(path)],
            details=assessment,
        )

    def evaluate(self, result: RunResult) -> StepResult:
        from abevalflow.aeh_scoring import DEFAULT_AEH_THRESHOLD
        from abevalflow.execution.artifacts import eval_dir_name
        from abevalflow.execution.cluster import runner_environment
        from abevalflow.execution.harbor import HarborRunner, RunnerError
        from abevalflow.results.aeh import aggregate_pairwise_run, aggregate_single_run, evaluation_reason

        config = self.config
        if not config.trial_image:
            raise RunnerError("Tier 2 requires --trial-image or ABEVAL_TRIAL_IMAGE to prepare tasks")
        metadata = config.metadata
        evaluation_policy = config.gate_policy.get_gate_policy("evaluation")
        minimum_reward = evaluation_policy.minimum_reward
        evaluation = self.submission / metadata.evaluation_files[-1]
        raw = yaml.safe_load(evaluation.read_text())
        models = raw.get("models") or {}
        model = config.model or (models if isinstance(models, str) else models.get("skill"))
        judge = config.judge_model or (models.get("judge") if isinstance(models, dict) else None)
        runner = HarborRunner(
            env_type=config.backend,
            model=config.model,
            judge_model=config.judge_model,
            image=config.trial_image,
            environment=runner_environment(config, self.reports),
            timeout=config.command_timeout,
            aeh_root=config.aeh_root,
            aeh_python=config.aeh_python,
            timeout_retries=config.timeout_retries,
            n_concurrent=config.n_concurrent,
        )
        tasks = config.output / "tasks"
        jobs = config.output / "jobs"
        threshold = evaluation_policy.threshold
        if threshold is None:
            threshold = DEFAULT_AEH_THRESHOLD
        regression = None
        if metadata.aeh_mode.value == "pairwise":
            control = self.submission / metadata.aeh_control_config
            execution = runner.run_pairwise(
                control,
                evaluation,
                self.reports,
                config.run_id,
                score_py_path=config.score_script,
                tasks_dir=tasks,
                jobs_dir=jobs,
            )
            report = aggregate_pairwise_run(
                Path(execution["treatment_dir"]),
                control_dir=Path(execution["control_dir"]),
                submission_name=config.name,
                threshold=threshold,
                minimum_reward=minimum_reward,
                treatment_config_path=evaluation,
                control_config_path=control,
                expected_cases={case.name for case in (self.submission / "cases").iterdir() if case.is_dir()},
            )
            regression = execution.get("regression_exit")
            exits = {arm: execution[f"{arm}_exit"] for arm in ("control", "treatment", "pairwise")}
            summaries = [Path(execution[f"{arm}_dir"]) / "summary.yaml" for arm in ("treatment", "control")]
        else:
            output = self.reports / eval_dir_name(evaluation, config.name) / config.run_id
            code = runner.run_single(evaluation, output, tasks_dir=tasks, jobs_dir=jobs)
            if not (output / "summary.yaml").is_file():
                return StepResult(
                    name="evaluate",
                    tier=2,
                    status="error",
                    verdict="unavailable",
                    reason=f"AEH treatment exited {code} without summary.yaml",
                    artifacts=[str(output.parent / f"{output.name}-attempts.json")],
                    details={"exit_codes": [code]},
                )
            report = aggregate_single_run(
                output, submission_name=config.name, threshold=threshold, config_path=evaluation
            )
            exits = {"treatment": code}
            summaries = [output / "summary.yaml"]
        path = self.reports / "report.json"
        artifacts = [str(path), *(str(summary) for summary in summaries)]
        report.setdefault("provenance", {}).update(
            commit_sha=config.revision,
            pipeline_run_id=config.run_id,
            plugin_name=config.plugin,
            built_image_ref=config.built_image_ref,
        )
        write_json(path, report)
        if regression is not None:
            exits["regression"] = regression
        codes = list(exits.values())
        if exits.get("pairwise", 0) != 0 or any(code not in (0, 1) for code in codes):
            return StepResult(
                name="evaluate",
                tier=2,
                status="error",
                verdict="unavailable",
                reason=(
                    "AEH exit codes "
                    + ", ".join(f"{arm}={code}" for arm, code in exits.items())
                    + "; "
                    + evaluation_reason(report, threshold)
                ),
                artifacts=artifacts,
                details={"exit_codes": codes, "aeh_exits": exits},
            )
        recommendation = report.get("summary", {}).get("recommendation", "fail")
        return StepResult(
            name="evaluate",
            tier=2,
            blocking=evaluation_policy.mode == "block",
            verdict=recommendation,
            reason=evaluation_reason(report, threshold),
            artifacts=artifacts,
            details={
                "exit_codes": codes,
                "aeh_exits": exits,
                "mode": metadata.aeh_mode.value,
                "model": model,
                "judge_model": judge,
            },
        )

    def report(self, result: RunResult) -> StepResult:
        from abevalflow.certification import compute_certification, load_profile
        from abevalflow.gates.aeh import evaluation_gate
        from abevalflow.gates.base import GateMode, GateResult, GateType, step_gate
        from abevalflow.operational_policy import check_operational_policy
        from abevalflow.reporting.markdown import render_markdown
        from abevalflow.reporting.scorecard import write_certification, write_scorecard
        from abevalflow.scorecard import Scorecard, apply_combination_logic
        from abevalflow.skill_structure import load_skill_structure_result

        metadata = self.config.metadata
        policy = self.config.gate_policy
        gates = []
        for step in result.steps:
            if step.tier is None or step.status == "skipped":
                continue
            if step.name == "evaluate" and step.status == "completed":
                gates.append(evaluation_gate(json.loads((self.reports / "report.json").read_text()), policy))
                continue
            gates.append(step_gate(step, policy))
        recorded = {step.name for step in result.steps}
        missing = [name for name in result.requested_steps if name != "report" and name not in recorded]
        if missing:
            gates.append(
                GateResult(
                    gate_type=GateType.QUALITY,
                    gate_name="execution",
                    policy_key="workflow",
                    passed=False,
                    score=0,
                    mode=GateMode.BLOCK,
                    message="Missing selected phases: " + ", ".join(missing),
                    details={"evidence_complete": False},
                )
            )
        certification_policy = (
            metadata.certification_policy if metadata and metadata.certification_policy else load_profile()
        )
        structure = load_skill_structure_result(self.reports / "skill-structure-validation.json")
        submission_valid = any(s.name == "submission" and s.verdict == "pass" for s in result.steps)
        certification = compute_certification(
            gates=gates,
            validation_passed=submission_valid,
            metadata_valid=metadata is not None,
            has_eval_assets=self.submission is not None,
            skill_structure_result=structure,
            policy=certification_policy,
            operational_policy_result=check_operational_policy(
                self.submission or self.skill,
                skill_dir=self.skill,
                limits=certification_policy.get_operational_limits(),
            ),
        )
        recommendation, reason = apply_combination_logic(gates, policy)
        scorecard = Scorecard(
            submission_name=self.config.name,
            pipeline_run_id=self.config.run_id,
            eval_engine="aeh",
            gates=gates,
            policy=policy,
            recommendation=recommendation,
            recommendation_reason=reason,
            evidence_complete=result.evidence_complete,
            certification=certification,
            provenance={
                "commit_sha": self.config.revision,
                "plugin_name": self.config.plugin,
                "built_image_ref": self.config.built_image_ref,
                "evaluator_version": result.evaluator_version,
                "source_digest": next(
                    (s.details.get("source_digest") for s in result.steps if s.name == "prepare"), None
                ),
            },
        )
        write_scorecard(scorecard, self.reports)
        write_certification(scorecard, self.reports)
        report_path = self.reports / "report.json"
        if report_path.is_file():
            from abevalflow.report import AnalysisResult

            (self.reports / "report.md").write_text(
                render_markdown(AnalysisResult.model_validate_json(report_path.read_text()))
            )
        summary = [
            f"# {self.config.name}",
            f"Run: {self.config.run_id}",
            f"Recommendation: {recommendation.value}",
            "",
            "| Step | Status | Verdict | Reason |",
            "| --- | --- | --- | --- |",
        ]
        summary += [f"| {s.name} | {s.status} | {s.verdict} | {s.reason.replace('|', '/')} |" for s in result.steps]
        (self.reports / "scorecard.md").write_text("\n".join(summary) + "\n")
        from abevalflow.reporting.html import render_evidence_index, render_skill_report

        html_report, score_image = render_skill_report(
            self.reports,
            result,
            scorecard.model_dump(mode="json"),
        )
        evidence_index = render_evidence_index(self.reports)
        return StepResult(
            name="report",
            artifacts=[
                str(self.reports / "scorecard.json"),
                str(self.reports / "scorecard.md"),
                str(html_report),
                str(score_image),
                str(evidence_index),
            ],
        )
