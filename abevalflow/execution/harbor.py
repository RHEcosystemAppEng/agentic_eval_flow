"""Harbor task generation and Kubernetes execution adapter."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, ClassVar

import yaml

from abevalflow.execution.artifacts import (
    eval_dir_name,
    materialize_aeh_case_outputs,
)
from abevalflow.execution.cleanup import cleanup_trials
from abevalflow.execution.cluster import trial_environment
from abevalflow.execution.runtime import AEHRuntime, resolve_runtime
from abevalflow.results.run import write_json


class EvaluationTimeout(TimeoutError):
    """The native AEH invocation or one of its trials exhausted timeout retries."""


def trial_timed_out(jobs: Path) -> bool:
    """Recognize native runtime timeout evidence, never a quality verdict or message substring."""
    timeout_types = {
        "AgentTimeoutError",
        "AgentSetupTimeoutError",
        "EnvironmentStartTimeoutError",
        "VerifierTimeoutError",
    }
    for path in jobs.glob("*/*/result.json"):
        try:
            info = json.loads(path.read_text()).get("exception_info") or {}
            if info.get("exception_type") in timeout_types:
                return True
        except (OSError, ValueError, TypeError, AttributeError):
            continue  # Existing evidence validation handles other runtime failures.
    return False


class RunnerError(Exception):
    """AEH could not produce the requested evaluation."""


@dataclass(repr=False)
class HarborRunner:
    """Run the pinned AEH Harbor backend with isolated task and job directories."""

    name: ClassVar[str] = "harbor"
    model: str | None = None
    judge_model: str | None = None
    image: str | None = None
    env_type: str = "kubernetes"
    environment: dict[str, str] | None = None
    timeout: int = 7200
    aeh_root: Path | None = None
    aeh_python: Path | None = None
    timeout_retries: int = 1
    n_concurrent: int = 1

    @property
    def aeh_runtime(self) -> AEHRuntime:
        return resolve_runtime(self.aeh_root, self.aeh_python)

    def run_pairwise(
        self,
        control_config: Path,
        treatment_config: Path,
        output_base: Path,
        run_id: str,
        score_py_path: Path | None = None,
        tasks_dir: Path | None = None,
        jobs_dir: Path | None = None,
    ) -> dict[str, Any]:
        """Execute both arms, then let AEH compare, check thresholds and render."""
        skill = eval_dir_name(treatment_config)
        scratch = tasks_dir.parent if tasks_dir else output_base.parent / "_eval_tmp"
        result: dict[str, Any] = {"skill_name": skill}
        for arm, config in (("control", control_config), ("treatment", treatment_config)):
            arm_id = f"{arm}-{run_id}"
            output = output_base / skill / arm_id
            tasks = scratch / f"aeh-{arm}-tasks-{run_id}"
            jobs = (jobs_dir.parent if jobs_dir else scratch) / f"aeh-{arm}-jobs-{run_id}"
            for directory in (tasks, jobs):
                directory.mkdir(parents=True, exist_ok=True)
            code = self.run_single(config, output, tasks_dir=tasks, jobs_dir=jobs)
            if not (output / "summary.yaml").is_file():
                raise RunnerError(f"AEH {arm} exited {code} without summary.yaml in {output}")
            result[f"{arm}_dir"] = str(output)
            result[f"{arm}_run_id"] = arm_id
            result[f"{arm}_exit"] = code

        runtime = self.aeh_runtime
        score = (score_py_path or runtime.script("score.py")).resolve()
        env = dict(self.environment if self.environment is not None else os.environ)
        env["AGENT_EVAL_RUNS_DIR"] = str(output_base.resolve())
        common = [
            "--run-id",
            result["treatment_run_id"],
            "--baseline",
            result["control_run_id"],
            "--config",
            str(treatment_config.resolve()),
        ]

        def invoke(*args: str) -> int:
            return runtime.run(
                [*args, *common], environment=env, timeout=self.timeout, cwd=treatment_config.parent.resolve()
            )

        model = ["--model", self.judge_model] if self.judge_model else []
        result["pairwise_exit"] = invoke(str(score), "pairwise", "--judge", "pairwise", *model)
        if result["pairwise_exit"] == 0:
            # Harbor applies per-arm thresholds before comparison. Only this
            # post-comparison check can measure AEH's pairwise regression.
            result["regression_exit"] = invoke(str(score), "regression")
            report = score.with_name("report.py")
            if report.is_file() and invoke(str(report)):
                print("WARNING: treatment report.html may lack the pairwise section")
        return result

    def run_single(
        self,
        config: Path,
        output: Path,
        tasks_dir: Path | None = None,
        jobs_dir: Path | None = None,
    ) -> int:
        """Generate the tasks once, then let AEH execute and map the job."""
        output.mkdir(parents=True, exist_ok=True)

        raw = (yaml.safe_load(config.read_text()) or {}) if config.is_file() else {}
        models = raw.get("models")
        model = self.model or (models.get("skill") if isinstance(models, dict) else models)
        if not model:
            raise RunnerError("Harbor runner requires an arm config with models.skill or an explicit --model.")

        runtime = self.aeh_runtime
        tasks_dir = tasks_dir or output / "tasks"
        jobs_dir = jobs_dir or output / "jobs"
        tasks_prepared = bool(self.image)
        if tasks_prepared:
            self._prepare_enriched_tasks(config, tasks_dir, raw=raw)
        cmd = [
            "-m",
            "agent_eval.harbor.run",
            "--config",
            str(config.resolve()),
            "--output",
            str(output.resolve()),
            "--tasks-dir",
            str(Path(tasks_dir).resolve()),
            "--jobs-dir",
            str(Path(jobs_dir).resolve()),
            "--env",
            self.env_type,
            "--n-concurrent",
            str(self.n_concurrent),
        ]
        cmd.extend(["--model", model])
        if self.image:
            cmd.extend(["--image", self.image])
        if self.judge_model and not tasks_prepared:
            cmd.extend(["--judge-model", self.judge_model])
        code = self._run_with_timeout_retries(runtime, cmd, config, output, Path(jobs_dir))

        try:
            materialize_aeh_case_outputs(
                Path(config),
                Path(output),
                Path(jobs_dir),
                Path(tasks_dir),
            )
        except Exception as exc:
            print(f"WARN: failed to materialize AEH case outputs: {exc}")

        try:
            from abevalflow.harbor_extensions.aeh_paths import rewrite_harbor_job_dir

            rewritten = rewrite_harbor_job_dir(Path(output) / "run_result.json")
            if rewritten:
                print(f"Rewrote harbor_job_dir -> {rewritten}")
        except Exception as exc:
            print(f"WARN: failed to rewrite harbor_job_dir: {exc}")

        return code

    def _run_with_timeout_retries(self, runtime, cmd, config: Path, output: Path, jobs: Path) -> int:
        """Retry only the timed-out arm; scans, reviews, the other arm, and reporting run once."""
        attempts = []
        history = output.parent / f"{output.name}-attempts.json"
        for attempt in range(1, self.timeout_retries + 2):
            timed_out = False
            try:
                code = runtime.run(cmd, environment=self.environment, timeout=self.timeout, cwd=config.parent.resolve())
                timed_out = trial_timed_out(jobs)
            except subprocess.TimeoutExpired:
                timed_out = True
                code = None
            except KeyboardInterrupt:
                cleanup_trials(jobs, self.environment)
                raise
            record = {
                "attempt": attempt,
                "timed_out": timed_out,
                "exit_code": code,
                "finished_at": datetime.now(UTC).isoformat(),
            }
            attempts.append(record)
            write_json(history, attempts)
            if not timed_out:
                if code not in (0, 1):
                    cleanup_trials(jobs, self.environment)
                return code
            # run_process has already stopped the entire local process group.
            # Await remote deletion before another attempt OR another skill may start.
            cleanup_trials(jobs, self.environment)
            record["cleanup_completed"] = True
            write_json(history, attempts)
            if attempt > self.timeout_retries:
                raise EvaluationTimeout(f"AEH timed out after {attempt} attempt(s)")
            archive = output.parent / f"{output.name}-timeouts" / f"attempt-{attempt}"
            archive.mkdir(parents=True, exist_ok=False)
            if output.exists():
                shutil.move(str(output), archive / "output")
            if jobs.exists():
                shutil.move(str(jobs), archive / "jobs")
            output.mkdir(parents=True, exist_ok=True)
            print(f"AEH timeout: retrying attempt {attempt + 1}/{self.timeout_retries + 1}")
        raise AssertionError("Unreachable timeout retry state")

    def _prepare_enriched_tasks(self, config: Path, tasks_dir: Path, *, raw: dict | None = None) -> None:
        """Generate upstream tasks and prepare their application-owned inputs."""

        from abevalflow.harbor_extensions.aeh_task_enrichment import enrich_harbor_tasks

        if tasks_dir.exists():
            for child in tasks_dir.iterdir():
                if child.is_dir():
                    shutil.rmtree(child)
                else:
                    child.unlink()
        else:
            tasks_dir.mkdir(parents=True, exist_ok=True)

        if raw is None:
            raw = yaml.safe_load(config.read_text()) or {}
        runtime = self.aeh_runtime
        command = [
            str(runtime.task_generator),
            "--config",
            str(config.resolve()),
            "--out",
            str(tasks_dir.resolve()),
            "--image",
            self.image,
        ]
        # Generation flags are rejected by harbor.run when reusing prepared tasks.
        if self.judge_model:
            command.extend(["--judge-model", self.judge_model])
        execution = raw.get("execution") or {}
        for key in ("agent_timeout", "verifier_timeout"):
            if key in execution:
                deadline = execution[key]
                if type(deadline) is not int or deadline <= 0:
                    raise RunnerError(f"execution.{key} must be a positive integer in seconds")
                command.extend(["--" + key.replace("_", "-"), str(deadline)])
        if runtime.run(command, environment=self.environment, timeout=self.timeout, cwd=config.parent.resolve()) != 0:
            raise RunnerError("AEH task generation failed")
        n = enrich_harbor_tasks(
            tasks_dir,
            config_path=Path(config),
            skill_model=self.model,
            raw=raw,
            runtime_env=trial_environment(self.environment if self.environment is not None else os.environ),
        )
        print(f"Enriched {n} Harbor task package(s)")
