"""Harbor execution, pairwise comparison, contracts."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest
import yaml

from abevalflow.execution.artifacts import eval_dir_name, materialize_aeh_case_outputs
from abevalflow.execution.harbor import HarborRunner, RunnerError


@pytest.fixture(autouse=True)
def external_aeh_runtime(tmp_path, monkeypatch):
    import sys

    from abevalflow.execution.runtime import AEHRuntime

    runtime = AEHRuntime(tmp_path / "external-aeh", Path(sys.executable))
    for relative in (
        "agent_eval/harbor/run.py",
        "agent_eval/harbor/templates/task.toml.tmpl",
        "agent_eval/harbor/templates/instruction.md.tmpl",
        "agent_eval/harbor/templates/test.sh.tmpl",
        "skills/eval-dataset/scripts/harbor.py",
        "skills/eval-run/scripts/score.py",
        "skills/eval-run/scripts/report.py",
    ):
        path = runtime.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("")
    monkeypatch.setenv("ABEVAL_AEH_ROOT", str(runtime.root))
    return runtime


class TestMaterializeAehCaseOutputs:
    """Bridge Harbor verifier/output → run_dir/cases/<id>/output."""

    def test_copies_verifier_output(self, tmp_path: Path):
        config = tmp_path / "eval.yaml"
        config.write_text(
            yaml.dump(
                {
                    "skill": "demo",
                    "outputs": [{"path": "output"}],
                }
            )
        )
        jobs = tmp_path / "jobs" / "job-1"
        trial = jobs / "case-001__AbCdEf"
        src = trial / "verifier" / "output"
        src.mkdir(parents=True)
        (src / "greeting.txt").write_text("Hello, World!")

        out = tmp_path / "run-out"
        n = materialize_aeh_case_outputs(config, out, jobs_dir=tmp_path / "jobs")
        assert n == 1
        copied = out / "cases" / "case-001" / "output" / "greeting.txt"
        assert copied.is_file()
        assert copied.read_text() == "Hello, World!"

    def test_falls_back_to_artifacts(self, tmp_path: Path):
        config = tmp_path / "eval.yaml"
        config.write_text(yaml.dump({"skill": "demo", "outputs": [{"path": "output"}]}))
        jobs = tmp_path / "jobs" / "job-1"
        trial = jobs / "case-001"
        art = trial / "verifier" / "artifacts"
        art.mkdir(parents=True)
        (art / "out.txt").write_text("x")
        out = tmp_path / "run-out"
        n = materialize_aeh_case_outputs(config, out, jobs_dir=tmp_path / "jobs")
        assert n == 1
        assert (out / "cases" / "case-001" / "output" / "out.txt").read_text() == "x"

    def test_preserves_expected_cases_and_copies_only_claude_final_response(self, tmp_path: Path):
        config = tmp_path / "eval.yaml"
        config.write_text("outputs: [{path: output}]\n")
        tasks = tmp_path / "tasks"
        for case in ("case__full-name", "no-trial"):
            task = tasks / case
            task.mkdir(parents=True)
            (task / "task.toml").touch()
        jobs = tmp_path / "jobs"
        trial = jobs / "job-1" / "case__short__XyZ"
        agent = trial / "agent"
        agent.mkdir(parents=True)
        (trial / "result.json").write_text('{"task_name":"suite/case__full-name"}')
        (agent / "claude-code.txt").write_text(
            "malformed line\n"
            '{"type":"user","message":"prompt text"}\n'
            '{"type":"assistant","message":"intermediate text"}\n'
            '{"type":"result","result":"WARNING: required CR is missing."}\n'
        )

        out = tmp_path / "run-out"
        assert materialize_aeh_case_outputs(config, out, jobs, tasks) == 0
        cases = out / "cases"
        assert sorted(case.name for case in cases.iterdir()) == ["case__full-name", "no-trial"]
        assert (cases / "case__full-name" / ".abeval-final-response.txt").read_text() == (
            "WARNING: required CR is missing.\n"
        )
        assert not list((cases / "no-trial").iterdir())

    def test_copies_last_codex_message_and_clears_replaced_evidence(self, tmp_path: Path):
        config = tmp_path / "eval.yaml"
        config.write_text("outputs: [{path: output}]\n")
        jobs = tmp_path / "jobs"
        trial = jobs / "job-1" / "case-a__XyZ"
        agent = trial / "agent"
        agent.mkdir(parents=True)
        (trial / "result.json").write_text("{}")
        transcript = agent / "codex.txt"
        transcript.write_text(
            '{"type":"item.completed","item":{"type":"agent_message","text":"Working"}}\n'
            '{"type":"item.completed","item":{"type":"command_execution","output":"tool output"}}\n'
            '{"type":"item.completed","item":{"type":"agent_message","text":"Done"}}\n'
        )
        out = tmp_path / "run-out"
        case = out / "cases" / "case-a"
        stale_output = case / "output"
        stale_output.mkdir(parents=True)
        (stale_output / "stale.yaml").touch()

        materialize_aeh_case_outputs(config, out, jobs)
        assert (case / ".abeval-final-response.txt").read_text() == "Done\n"
        assert not stale_output.exists()

        transcript.unlink()
        materialize_aeh_case_outputs(config, out, jobs)
        assert not (case / ".abeval-final-response.txt").exists()


class TestHarborRunner:
    """Test HarborRunner execution."""

    def test_harbor_runner_name(self):
        """Harbor runner should have correct name."""
        runner = HarborRunner()
        assert runner.name == "harbor"

    def test_harbor_runner_default_env_type(self):
        """Harbor runner should default to kubernetes env."""
        runner = HarborRunner()
        assert runner.env_type == "kubernetes"

    def test_harbor_runner_custom_env_type(self):
        """Harbor runner should accept custom env type."""
        runner = HarborRunner(env_type="podman")
        assert runner.env_type == "podman"

    @patch("abevalflow.execution.process.run_process")
    def test_harbor_runner_execute_basic(self, mock_run, tmp_path):
        """Harbor runner should call harbor.run with correct args."""
        mock_run.return_value = 0
        runner = HarborRunner(model="test-model")

        config = tmp_path / "eval.yaml"
        config.write_text(yaml.dump({"skill": "demo", "models": {"skill": "m"}}))
        output = tmp_path / "output"

        exit_code = runner.run_single(config, output)

        assert exit_code == 0
        mock_run.assert_called_once()
        call_args = mock_run.call_args[0][0]

        assert "-m" in call_args
        assert "agent_eval.harbor.run" in call_args
        assert mock_run.call_args.kwargs["cwd"] == config.parent
        assert "--config" in call_args
        assert "--output" in call_args
        assert "--environment-import-path" not in call_args
        assert call_args[call_args.index("--env") + 1] == "kubernetes"
        assert "--model" in call_args
        assert "test-model" in call_args

    @patch("abevalflow.harbor_extensions.aeh_task_enrichment.enrich_harbor_tasks", return_value=1)
    @patch("abevalflow.execution.process.run_process", return_value=0)
    def test_configured_model_and_verifier_timeout(self, run, enrich, tmp_path):
        config = tmp_path / "eval.yaml"
        config.write_text("models: {skill: arm-model}\nexecution: {verifier_timeout: 1200}\n")
        HarborRunner(image="trial:test", judge_model="review-model").run_single(
            config, tmp_path / "output", tasks_dir=tmp_path / "tasks"
        )
        generate, execute = [call.args[0] for call in run.call_args_list]
        assert generate[generate.index("--judge-model") + 1] == "review-model"
        assert "--judge-model" not in execute
        assert generate[generate.index("--verifier-timeout") + 1] == "1200"
        assert execute[execute.index("--model") + 1] == "arm-model"

    @patch("abevalflow.execution.process.run_process")
    def test_harbor_runner_execute_with_image(self, mock_run, tmp_path):
        """Harbor runner should pass image flag when set."""
        mock_run.return_value = 0
        runner = HarborRunner(model="test-model", image="quay.io/test/image:v1")

        config = tmp_path / "eval.yaml"
        config.write_text(yaml.dump({"skill": "demo", "models": {"skill": "m"}}))
        output = tmp_path / "output"

        runner.run_single(config, output)

        call_args = mock_run.call_args[0][0]
        assert "--image" in call_args
        assert "quay.io/test/image:v1" in call_args

    @patch("abevalflow.execution.process.run_process")
    def test_harbor_runner_prepares_enriched_tasks(self, mock_run, tmp_path):
        """With image + tasks_dir, runner generates and enriches Harbor tasks."""
        mock_run.return_value = 0
        runner = HarborRunner(model="test-model", image="quay.io/test/image:v1")
        config = tmp_path / "eval.yaml"
        config.write_text(yaml.dump({"skill": "demo", "models": {"skill": "m"}}))
        output = tmp_path / "output"
        tasks_dir = tmp_path / "tasks"

        with patch.object(runner, "_prepare_enriched_tasks") as prepare:
            runner.run_single(config, output, tasks_dir=tasks_dir)

        prepare.assert_called_once()
        assert prepare.call_args[0][1] == tasks_dir

    @patch("abevalflow.execution.process.run_process")
    def test_harbor_runner_omits_regenerate_after_enrichment(self, mock_run, tmp_path):
        """--regenerate must NOT be passed when tasks were just prepared+
        enriched in this same call: agent_eval.harbor.run's --regenerate
        unconditionally purges and re-generates task packages via bare
        upstream generate_tasks(), which has no knowledge of our enrichment
        (mock-mcp schema/fixture staging, skills/, annotations.yaml, reward
        injection) -- silently wiping it before Harbor uploads the task to a
        trial pod. See the comment at the --regenerate call site for the
        real-world failure this caused.
        """
        mock_run.return_value = 0
        runner = HarborRunner(model="test-model", image="quay.io/test/image:v1")
        config = tmp_path / "eval.yaml"
        config.write_text(yaml.dump({"skill": "demo", "models": {"skill": "m"}}))
        output = tmp_path / "output"
        tasks_dir = tmp_path / "tasks"

        with patch.object(runner, "_prepare_enriched_tasks"):
            runner.run_single(config, output, tasks_dir=tasks_dir)

        call_args = mock_run.call_args[0][0]
        assert "--regenerate" not in call_args

    @patch("abevalflow.execution.process.run_process")
    def test_harbor_runner_omits_judge_model_after_enrichment(self, mock_run, tmp_path):
        """--judge-model must also be omitted after enrichment: agent_eval.
        harbor.run hard-rejects --judge-model against pre-generated tasks
        unless --regenerate is also passed, and AEH's generator already bundled the judge override."""
        mock_run.return_value = 0
        runner = HarborRunner(model="test-model", judge_model="judge-model", image="quay.io/test/image:v1")
        config = tmp_path / "eval.yaml"
        config.write_text(yaml.dump({"skill": "demo", "models": {"skill": "m"}}))
        output = tmp_path / "output"
        tasks_dir = tmp_path / "tasks"

        with patch.object(runner, "_prepare_enriched_tasks"):
            runner.run_single(config, output, tasks_dir=tasks_dir)

        call_args = mock_run.call_args[0][0]
        assert "--judge-model" not in call_args
        assert "--model" in call_args
        assert "test-model" in call_args

    @patch("abevalflow.execution.process.run_process")
    def test_harbor_runner_reuses_tasks_without_rewriting_them(self, mock_run, tmp_path):
        """Reusing prepared tasks must preserve fixtures and annotations."""
        mock_run.return_value = 0
        runner = HarborRunner(model="test-model", judge_model="judge-model")
        config = tmp_path / "eval.yaml"
        config.write_text(yaml.dump({"skill": "demo", "models": {"skill": "m"}}))
        output = tmp_path / "output"
        tasks_dir = tmp_path / "tasks"

        runner.run_single(config, output, tasks_dir=tasks_dir)

        call_args = mock_run.call_args[0][0]
        assert "--regenerate" not in call_args

    def test_harbor_runner_requires_model(self):
        """Harbor runner should fail fast without model."""
        runner = HarborRunner()  # No model
        config = Path("/tmp/eval.yaml")
        output = Path("/tmp/output")

        try:
            with patch.object(Path, "mkdir"):
                runner.run_single(config, output)
            assert False, "Should have raised RunnerError"
        except RunnerError as e:
            assert "model" in str(e).lower()


class TestEvalNamingAndComparison:
    """Test the run layout expected by AEH."""

    def test_read_skill_name_from_config(self, tmp_path):
        """eval_dir_name should extract skill from eval.yaml."""
        config_path = tmp_path / "eval.yaml"
        config_path.write_text(yaml.dump({"skill": "my-test-skill"}))

        skill_name = eval_dir_name(config_path)

        assert skill_name == "my-test-skill"

    def test_read_skill_name_fallback_to_stem(self, tmp_path):
        """eval_dir_name should fall back to filename stem if no skill field."""
        config_path = tmp_path / "my-config.yaml"
        config_path.write_text(yaml.dump({"models": {"skill": "claude"}}))

        skill_name = eval_dir_name(config_path)

        assert skill_name == "my-config"

    def test_read_skill_name_handles_missing_file(self, tmp_path):
        """eval_dir_name should fall back to stem for missing file."""
        config_path = tmp_path / "missing.yaml"

        skill_name = eval_dir_name(config_path)

        assert skill_name == "missing"

    def test_read_skill_name_uses_name_when_skill_absent(self, tmp_path):
        """Prompt-mode evals name the reports leaf from eval.yaml name."""
        config_path = tmp_path / "eval.yaml"
        config_path.write_text(
            yaml.dump(
                {
                    "name": "forge-eval-rubrics",
                    "execution": {"prompt": "{{ input.prompt }}"},
                }
            )
        )

        assert eval_dir_name(config_path) == "forge-eval-rubrics"

    def test_read_skill_name_prefers_skill_over_name(self, tmp_path):
        config_path = tmp_path / "eval.yaml"
        config_path.write_text(yaml.dump({"skill": "sample-skill", "name": "forge-eval-rubrics"}))

        assert eval_dir_name(config_path) == "sample-skill"

    def test_read_skill_name_uses_execution_skill(self, tmp_path):
        config_path = tmp_path / "eval.yaml"
        config_path.write_text(
            yaml.dump(
                {
                    "name": "forge-eval-rubrics",
                    "execution": {"skill": "rfe.create", "mode": "case"},
                }
            )
        )

        assert eval_dir_name(config_path) == "rfe.create"


class TestEvalDirName:
    def test_fallback_submission_name(self, tmp_path):

        config_path = tmp_path / "eval.yaml"
        config_path.write_text(yaml.dump({"execution": {"prompt": "hi"}}))
        assert eval_dir_name(config_path, fallback="sample-skill") == "sample-skill"

    def test_sanitizes_name(self, tmp_path):

        config_path = tmp_path / "eval.yaml"
        config_path.write_text(yaml.dump({"name": "Forge Eval Rubrics"}))
        assert eval_dir_name(config_path, fallback="sub") == "forge-eval-rubrics"


class TestPairwiseExecution:
    """Test pairwise A/B comparison execution."""

    @patch("abevalflow.execution.process.run_process")
    def test_pairwise_creates_correct_directories(self, mock_run, tmp_path):
        """run_pairwise should create control and treatment directories."""
        mock_run.return_value = 0

        control_config = tmp_path / "eval-control.yaml"
        treatment_config = tmp_path / "eval-treatment.yaml"
        output_base = tmp_path / "output"

        control_config.write_text(yaml.dump({"skill": "test-skill"}))
        treatment_config.write_text(yaml.dump({"skill": "test-skill"}))

        runner = HarborRunner(model="test-model", judge_model="anthropic:/judge-override")

        # Mock summary.yaml creation
        def create_summary(*args, **kwargs):
            result = 0
            # Create summary.yaml after "execution"
            control_dir = output_base / "test-skill" / "control-run-123"
            treatment_dir = output_base / "test-skill" / "treatment-run-123"
            control_dir.mkdir(parents=True, exist_ok=True)
            treatment_dir.mkdir(parents=True, exist_ok=True)
            (control_dir / "summary.yaml").write_text(yaml.dump({"mean_reward": 0.5}))
            (treatment_dir / "summary.yaml").write_text(yaml.dump({"mean_reward": 0.6}))
            return result

        mock_run.side_effect = create_summary

        # Mock score.py path
        score_py = tmp_path / "score.py"
        score_py.write_text("# mock")

        result = runner.run_pairwise(
            control_config=control_config,
            treatment_config=treatment_config,
            output_base=output_base,
            run_id="run-123",
            score_py_path=score_py,
        )
        (comparison,) = [call.args[0] for call in mock_run.call_args_list if "pairwise" in call.args[0]]
        (regression,) = [call.args[0] for call in mock_run.call_args_list if "regression" in call.args[0]]
        assert regression[regression.index("--baseline") + 1] == result["control_run_id"]
        assert regression[regression.index("--run-id") + 1] == result["treatment_run_id"]
        assert result["regression_exit"] == 0
        assert comparison[comparison.index("--judge") + 1] == "pairwise"
        assert comparison[comparison.index("--model") + 1] == "anthropic:/judge-override"

        assert "control_dir" in result
        assert "treatment_dir" in result
        assert "control-run-123" in result["control_dir"]
        assert "treatment-run-123" in result["treatment_dir"]

    @patch("abevalflow.execution.process.run_process")
    def test_pairwise_regenerates_report_html_with_baseline(self, mock_run, tmp_path):
        """After pairwise, call report.py --baseline so HTML includes pairwise."""
        mock_run.return_value = 0

        control_config = tmp_path / "eval-control.yaml"
        treatment_config = tmp_path / "eval-treatment.yaml"
        output_base = tmp_path / "output"
        control_config.write_text(yaml.dump({"skill": "test-skill"}))
        treatment_config.write_text(yaml.dump({"skill": "test-skill"}))

        score_py = tmp_path / "score.py"
        score_py.write_text("# mock")
        report_py = tmp_path / "report.py"
        report_py.write_text("# mock")

        def create_summary(*args, **kwargs):
            control_dir = output_base / "test-skill" / "control-run-123"
            treatment_dir = output_base / "test-skill" / "treatment-run-123"
            control_dir.mkdir(parents=True, exist_ok=True)
            treatment_dir.mkdir(parents=True, exist_ok=True)
            (control_dir / "summary.yaml").write_text(yaml.dump({"mean_reward": 0.5}))
            (treatment_dir / "summary.yaml").write_text(
                yaml.dump({"mean_reward": 0.6, "pairwise": {"wins_a": 0, "ties": 1}})
            )
            return 0

        mock_run.side_effect = create_summary
        runner = HarborRunner(model="test-model")

        # HarborRunner.run_single also uses subprocess; stub it so only pairwise+report run.
        with patch.object(HarborRunner, "run_single", return_value=0):
            # Still need summary.yaml present before pairwise — create them up front.
            control_dir = output_base / "test-skill" / "control-run-123"
            treatment_dir = output_base / "test-skill" / "treatment-run-123"
            control_dir.mkdir(parents=True, exist_ok=True)
            treatment_dir.mkdir(parents=True, exist_ok=True)
            (control_dir / "summary.yaml").write_text(yaml.dump({"mean_reward": 0.5}))
            (treatment_dir / "summary.yaml").write_text(yaml.dump({"mean_reward": 0.6}))

            runner.run_pairwise(
                control_config=control_config,
                treatment_config=treatment_config,
                output_base=output_base,
                run_id="run-123",
                score_py_path=score_py,
            )

        cmds = [" ".join(str(x) for x in call.args[0]) for call in mock_run.call_args_list]
        report_cmds = [c for c in cmds if "report.py" in c]
        assert report_cmds, f"expected report.py invoke, got: {cmds}"
        assert "--baseline" in report_cmds[0]
        assert "control-run-123" in report_cmds[0]
        assert "treatment-run-123" in report_cmds[0]

    def test_pairwise_fails_fast_on_missing_summary(self, tmp_path):
        """run_pairwise should fail fast if control produces no summary.yaml."""
        control_config = tmp_path / "eval-control.yaml"
        treatment_config = tmp_path / "eval-treatment.yaml"
        output_base = tmp_path / "output"

        control_config.write_text(yaml.dump({"skill": "test-skill"}))
        treatment_config.write_text(yaml.dump({"skill": "test-skill"}))

        runner = HarborRunner(model="test-model")

        with patch("abevalflow.execution.process.run_process", return_value=0):
            try:
                runner.run_pairwise(
                    control_config=control_config,
                    treatment_config=treatment_config,
                    output_base=output_base,
                    run_id="run-123",
                )
                assert False, "Should have raised RunnerError"
            except RunnerError as e:
                assert "summary.yaml" in str(e).lower()


@pytest.mark.parametrize("output", ["report.md", "output/report.md"])
def test_native_final_step_artifact_takes_precedence_over_legacy_output(tmp_path, output):
    config = tmp_path / "eval.yaml"
    config.write_text("outputs: [{path: " + output.split("/")[0] + "}]\n")
    jobs = tmp_path / "jobs"
    earlier = jobs / "job/case__123/verifier" / output
    earlier.parent.mkdir(parents=True)
    earlier.write_text("old")
    result = tmp_path / "reports"
    final = result / "cases/case" / output
    final.parent.mkdir(parents=True)
    final.write_text("native final step")
    (result / "summary.yaml").write_text("{}")
    assert materialize_aeh_case_outputs(config, result, jobs) == 1
    assert final.read_text() == "native final step"


def test_materialization_ignores_links_outside_case(tmp_path):
    config = tmp_path / "eval.yaml"
    config.write_text("outputs: [{path: nested/output}, {path: result}]")
    jobs = tmp_path / "jobs"
    trial = jobs / "one" / "case__id"
    evidence = trial / "verifier/result"
    evidence.mkdir(parents=True)
    outside = tmp_path / "output"
    outside.write_text("unrelated")
    (evidence / "linked").symlink_to(outside)
    (evidence / "file").write_text("ok")
    out = tmp_path / "report"
    case = out / "cases/case"
    case.mkdir(parents=True)
    (case / "nested").symlink_to(tmp_path, target_is_directory=True)
    materialize_aeh_case_outputs(config, out, jobs)
    assert outside.read_text() == "unrelated"
    assert sorted(p.name for p in (case / "result").iterdir()) == ["file"]
