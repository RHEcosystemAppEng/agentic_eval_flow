"""Native task preparation and opt-in tests against a complete upstream runtime."""

import json
import os
import subprocess
import tomllib
from pathlib import Path

import pytest
import yaml

from abevalflow.execution.harbor import HarborRunner
from abevalflow.execution.runtime import resolve_runtime
from abevalflow.harbor_extensions.aeh_task_enrichment import enrich_harbor_tasks


@pytest.fixture
def mock_submission(tmp_path):
    pack = tmp_path / "pack"
    skill = pack / "skills/demo"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text("---\nname: demo\ndescription: Use when checking a fixture.\n---\n# Demo\n")
    (pack / "mcps.json").write_text(
        json.dumps(
            {
                "mcpServers": {
                    "fixture": {"url": "https://unused.invalid/mcp"},
                    "unmocked": {"command": "must-not-run", "env": {"TOKEN": "${REAL_TOKEN}"}},
                }
            }
        )
    )
    submission = tmp_path / "submissions/pack/demo"
    schema = submission.parent / "mcp-servers/fixture/schema.json"
    schema.parent.mkdir(parents=True)
    schema.write_text(
        json.dumps(
            {
                "name": "fixture",
                "version": "1.0.0",
                "tools": [
                    {
                        "name": "lookup",
                        "description": "Read the case value",
                        "inputSchema": {"type": "object", "properties": {}},
                        "outputSchema": {"type": "object", "properties": {"value": {"type": "string"}}},
                        "outputExample": {"value": "fallback"},
                    }
                ],
            }
        )
    )
    for case, value in (("case-001", "first"), ("case-002", "second")):
        directory = submission / "cases" / case
        fixture = directory / "mock-mcps/fixture/fixture.json"
        fixture.parent.mkdir(parents=True)
        fixture.write_text(json.dumps({"sequence": [{"tool": "lookup", "input": {}, "output": {"value": value}}]}))
        (directory / "input.yaml").write_text("prompt: Read the fixture\n")
        (directory / "annotations.yaml").write_text(f"expected: {value}\n")
    config = submission / "eval.yaml"
    config.write_text(
        yaml.safe_dump(
            {
                "skill": "demo",
                "runner": {"type": "claude-code", "plugin_dirs": ["../../../pack"]},
                "models": {"skill": "test-agent"},
                "dataset": {"path": "cases"},
                "execution": {"arguments": "{prompt}"},
                "judges": [
                    {
                        "name": "ground_truth",
                        "type": "check",
                        "check": (
                            "return outputs['annotations'].get('expected') in ('first', 'second'), "
                            "'ground truth loaded'"
                        ),
                    }
                ],
            }
        )
    )
    authored = yaml.safe_load(config.read_text())
    (submission / "eval-treatment.yaml").write_text(yaml.safe_dump(authored))
    authored["runner"]["plugin_dirs"] = ["../../../pack-mcp-only"]
    (submission / "eval-control.yaml").write_text(yaml.safe_dump(authored))
    return config


def test_native_mcp_inputs_preserve_fixtures_without_rewriting_verifier(mock_submission, tmp_path):
    tasks = tmp_path / "tasks"
    script = "#!/bin/bash\npython3 -m agent_eval.harbor.reward --config /tests/eval.yaml --case-dir /workspace\n"
    for case in ("case-001", "case-002"):
        task = tasks / case
        (task / "tests").mkdir(parents=True)
        (task / "task.toml").write_text('[environment]\ndocker_image="trial:test"\nworkdir="/workspace"\n')
        (task / "tests/eval.yaml").write_text('dataset:\n  path: ""\n')
        (task / "tests/test.sh").write_text(script)
    assert enrich_harbor_tasks(tasks, config_path=mock_submission) == 2
    for case, expected in (("case-001", "first"), ("case-002", "second")):
        task = tasks / case
        native = tomllib.loads((task / "task.toml").read_text())["environment"]["mcp_servers"]
        assert [server["name"] for server in native] == ["fixture"]
        assert native[0]["transport"] == "stdio"
        assert native[0]["command"] == "python3"
        assert "/workspace/mock-mcps/fixture/fixture.json" in native[0]["args"]
        assert (task / "tests/test.sh").read_text() == script
        fixture = json.loads((task / "environment/mock-mcps/fixture/fixture.json").read_text())
        assert fixture["sequence"][0]["output"]["value"] == expected
        assert (task / "tests/cases/workspace/annotations.yaml").is_file()
        assert not (task / "environment/annotations.yaml").exists()


def test_submission_without_fixtures_registers_no_mcp_servers(mock_submission, tmp_path):
    import shutil

    for case in (mock_submission.parent / "cases").iterdir():
        shutil.rmtree(case / "mock-mcps")
    task = tmp_path / "tasks/case-001"
    (task / "tests").mkdir(parents=True)
    (task / "task.toml").write_text(
        '[environment]\ndocker_image="trial:test"\n'
        '[[environment.mcp_servers]]\nname="unmocked"\ntransport="stdio"\ncommand="must-not-run"\n'
    )
    (task / "tests/eval.yaml").write_text('dataset:\n  path: ""\n')
    assert enrich_harbor_tasks(task.parent, config_path=mock_submission) == 1
    assert tomllib.loads((task / "task.toml").read_text())["environment"]["mcp_servers"] == []


@pytest.mark.skipif(not os.environ.get("ABEVAL_TEST_AEH_ROOT"), reason="Complete external AEH runtime not selected")
def test_native_mcp_task_generation_preserves_runtime_sources(mock_submission, tmp_path):
    runtime = resolve_runtime(Path(os.environ["ABEVAL_TEST_AEH_ROOT"]))
    # The installer applies the packaged backport to the pinned checkout.
    runtime_diff = ["git", "-C", str(runtime.root), "diff", "--binary", "HEAD"]
    before = subprocess.check_output(runtime_diff)
    tasks = tmp_path / "native-tasks"
    runner = HarborRunner(model="test-agent", image="trial:test", aeh_root=runtime.root, aeh_python=runtime.python)
    runner._prepare_enriched_tasks(mock_submission, tasks)
    for task in sorted(tasks.iterdir()):
        check = (
            "import sys, tomllib; from pathlib import Path; from harbor.models.task.config import TaskConfig; "
            "config=TaskConfig.model_validate(tomllib.loads(Path(sys.argv[1]).read_text())); "
            "assert [s.name for s in config.environment.mcp_servers] == ['fixture']; "
            "assert config.environment.mcp_servers[0].transport == 'stdio'"
        )
        assert runtime.run(["-c", check, str(task / "task.toml")], environment=None, timeout=30) == 0
    assert subprocess.check_output(runtime_diff) == before


@pytest.mark.skipif(
    not (os.environ.get("ABEVAL_TEST_AEH_ROOT") and os.environ.get("ABEVAL_TEST_TRIAL_IMAGE")),
    reason="Complete AEH runtime and local trial image not selected",
)
@pytest.mark.parametrize("arm", ["control", "treatment"])
def test_trial_image_stdio_mock_and_native_verifier(mock_submission, tmp_path, arm):
    runtime = resolve_runtime(Path(os.environ["ABEVAL_TEST_AEH_ROOT"]))
    tasks = tmp_path / arm
    config = mock_submission.with_name(f"eval-{arm}.yaml")
    runner = HarborRunner(model="test-agent", image="trial:test", aeh_root=runtime.root, aeh_python=runtime.python)
    runner._prepare_enriched_tasks(config, tasks)
    code = """
import asyncio, json, os, shutil, subprocess
from pathlib import Path
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
for entry in Path("/inputs").iterdir():
    target = Path("/workspace") / entry.name
    if entry.is_dir():
        shutil.copytree(entry, target)
    else:
        shutil.copy2(entry, target)

async def check():
    config_dir = Path("/tmp/native-claude-config")
    config_dir.mkdir()
    os.environ["CLAUDE_CONFIG_DIR"] = str(config_dir)
    subprocess.run(["bash", "/tests/register-mcp.sh"], check=True)
    server = json.loads((config_dir / ".claude.json").read_text())["mcpServers"]["fixture"]
    params = StdioServerParameters(command=server["command"], args=server["args"])
    for _ in range(2):
        async with stdio_client(params) as streams:
            async with ClientSession(*streams) as session:
                await session.initialize()
                tools = await session.list_tools()
                assert any(tool.name == "lookup" for tool in tools.tools)
                result = await session.call_tool("lookup", {})
                assert not result.is_error, result
                assert os.environ["EXPECTED"] in json.dumps(result.model_dump()), result
asyncio.run(check())
with Path("/logs/verifier/test-stdout.txt").open("w") as output:
    subprocess.run(["/tests/test.sh"], stdout=output, stderr=subprocess.STDOUT, check=True)
reward = json.loads(Path("/logs/verifier/reward.json").read_text())
assert reward.get("reward") == 1.0 or reward.get("ground_truth") == 1.0, reward
print("Native stdio fixture and AEH verifier passed")
"""
    for case, expected in (("case-001", "first"), ("case-002", "second")):
        task = tasks / case
        assert not (task / "environment/skills").exists()
        register = (
            "import sys, tomllib; from pathlib import Path; "
            "from harbor.models.task.config import TaskConfig; "
            "from harbor.agents.installed.claude_code import ClaudeCode; "
            "config=TaskConfig.model_validate(tomllib.loads(Path(sys.argv[1]).read_text())); "
            "agent=ClaudeCode(logs_dir=Path(sys.argv[2]), model_name='test-agent', "
            "mcp_servers=config.environment.mcp_servers); "
            "Path(sys.argv[3]).write_text(agent._build_register_mcp_servers_command())"
        )
        assert (
            runtime.run(
                [
                    "-c",
                    register,
                    str(task / "task.toml"),
                    str(task / "agent-logs"),
                    str(task / "tests/register-mcp.sh"),
                ],
                environment=None,
                timeout=30,
            )
            == 0
        )
        subprocess.run(
            [
                "podman",
                "run",
                "--rm",
                "--network=none",
                "-i",
                "-v",
                f"{task / 'environment'}:/inputs:ro",
                "-v",
                f"{task / 'tests'}:/tests:ro",
                "-e",
                f"EXPECTED={expected}",
                "--entrypoint",
                "python3",
                os.environ["ABEVAL_TEST_TRIAL_IMAGE"],
                "-",
            ],
            input=code,
            text=True,
            check=True,
            timeout=120,
        )


@pytest.mark.skipif(not os.environ.get("ABEVAL_TEST_AEH_ROOT"), reason="Complete external AEH runtime not selected")
def test_native_profile_and_grounded_comparison(catalog):
    from abevalflow.config.runtime import resolve_config
    from abevalflow.workflow.operations import Operations
    from abevalflow.workflow.service import create_result

    runtime = resolve_runtime(Path(os.environ["ABEVAL_TEST_AEH_ROOT"]))
    submission = catalog["submission"]
    case = submission / "cases/case-001"
    case.mkdir(parents=True)
    (case / "input.yaml").write_text("prompt: inspect storage\n")
    (case / "annotations.yaml").write_text("expected: StorageLV\n")
    (submission / "eval-control.yaml").write_text("""runner:
  type: claude-code
  plugin_dirs: [../../../pack-mcp-only]
dataset: {path: cases}
models: {skill: test-agent}
outputs: [{path: output}]
judges:
- name: report
  type: check
  check: "return True, 'ok'"
""")
    authored = submission / "eval-treatment.yaml"
    profile = """extends: eval-control.yaml
execution: {skill: demo}
runner:
  plugin_dirs: !replace [../../../pack]
judges:
- name: pairwise
  type: llm
  reasoning_effort: medium
  prompt: 'Task {{ inputs }}. Criteria {{ annotations }}'
thresholds: {pairwise: {min_win_rate: 0.5}}
"""
    authored.write_text(profile)
    cfg = resolve_config({**catalog, "tiers": "2", "aeh_root": runtime.root, "aeh_python": runtime.python}, {})
    ops = Operations(cfg)
    result = create_result(cfg)
    ops.prepare(result)
    step = ops.validate_submission(result)
    assert step.verdict == "pass", step.reason
    assert authored.read_text() == profile
    config = ops.submission / authored.name
    resolved = yaml.safe_load(config.read_text())
    assert resolved["runner"]["plugin_dirs"] == ["../../../pack"]
    assert [j["name"] for j in resolved["judges"]] == ["report", "pairwise"]
    for arm in ("control", "treatment"):
        output = cfg.output / "demo" / arm / "cases/case-001/output"
        output.mkdir(parents=True)
        (output / "result.md").write_text(arm + "-artifact")

    code = """
import os, sys
from unittest.mock import patch
sys.path.insert(0, 'skills/eval-run/scripts')
import score
os.environ["AGENT_EVAL_RUNS_DIR"] = sys.argv[2]
common = ["--config", sys.argv[1], "--run-id", "treatment", "--baseline", "control"]
sys.argv = ["score.py", "pairwise", "--judge", "pairwise", "--model", "anthropic:/rits/demo", *common]
with patch.object(score, "_get_anthropic_client", return_value=object()), \\
     patch.object(score, "_call_judge", side_effect=[({"preferred": x}, None) for x in "AB"]) as call:
    score.main()
ab, ba = [item.args for item in call.call_args_list]
for item in call.call_args_list:
    assert item.kwargs["reasoning_effort"] == "medium"
assert ab[2] == ba[2] and "StorageLV" in ab[2] and "inspect storage" in ab[2]
assert ab[3].index("control-artifact") > ab[3].index("treatment-artifact")
assert ba[3].index("control-artifact") < ba[3].index("treatment-artifact")
sys.argv = ["score.py", "regression", *common]
score.main()
"""
    assert runtime.run(["-c", code, str(config), str(cfg.output)], environment=None, timeout=30) == 0
    summary = yaml.safe_load((cfg.output / "demo/treatment/summary.yaml").read_text())
    assert summary["pairwise"]["wins_a"] == 1


@pytest.mark.skipif(not os.environ.get("ABEVAL_TEST_AEH_ROOT"), reason="Complete external AEH runtime not selected")
@pytest.mark.parametrize("arm", ["control", "treatment"])
def test_native_skill_resolution_and_verifier_results(mock_submission, tmp_path, arm):
    """Exercise the upstream skill resolver and the actual job-to-summary mapper."""
    from abevalflow.results.aeh import aggregate_single_run

    runtime = resolve_runtime(Path(os.environ["ABEVAL_TEST_AEH_ROOT"]))
    config = mock_submission.with_name(f"eval-{arm}.yaml")
    tasks = tmp_path / "tasks"
    runner = HarborRunner(image="trial:test", judge_model="override", aeh_root=runtime.root, aeh_python=runtime.python)
    runner._prepare_enriched_tasks(config, tasks)
    for task in tasks.iterdir():
        assert not (task / "environment/skills").exists()
        assert yaml.safe_load((task / "tests/eval.yaml").read_text())["models"]["judge"] == "override"

    code = """
import os, sys, yaml
from pathlib import Path
from agent_eval.config import EvalConfig
from agent_eval.harbor.run import build_summary, _resolve_harbor_skill_roots
path, directory, arm = sys.argv[1:]
os.chdir(Path(path).parent)
config = EvalConfig.from_yaml(Path(path))
roots = _resolve_harbor_skill_roots(config, "claude-code")
assert bool(roots) == (arm == "treatment"), roots
if roots:
    assert (roots[0] / 'demo/SKILL.md').is_file()
trial = {"case_id": "one", "reward": 0.25, "per_judge": {"ground_truth": {"value": True}}}
assert build_summary({"trials": [trial, trial]}, config)["case_rewards"]["one"] is None
summary = build_summary({"trials": [trial]}, config)
Path(directory, "summary.yaml").write_text(yaml.safe_dump(summary))
"""
    assert runtime.run(["-c", code, str(config), str(tmp_path), arm], environment=None, timeout=30) == 0
    report = aggregate_single_run(tmp_path, config_path=config)
    assert report["scoring"]["case_reward_method"] == "aeh_verifier"
    assert report["mean_reward"] == report["trials"]["treatment"][0]["reward"] == 0.25
