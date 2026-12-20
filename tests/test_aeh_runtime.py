"""External runtime selection, process isolation, and installation failure contracts."""

import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

from abevalflow.execution import runtime as runtime_module
from abevalflow.execution.runtime import AEHRuntime, RuntimeUnavailable, install_runtime, resolve_runtime


def complete_runtime(root):
    runtime = AEHRuntime(root, Path(sys.executable))
    for path in [
        root / "agent_eval/harbor/run.py",
        *(
            root / "agent_eval/harbor/templates" / name
            for name in ("task.toml.tmpl", "instruction.md.tmpl", "test.sh.tmpl")
        ),
        runtime.task_generator,
        runtime.script("score.py"),
        runtime.script("report.py"),
    ]:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
    return runtime


def test_incomplete_wheel_installation_has_actionable_error(tmp_path):
    with pytest.raises(RuntimeUnavailable, match="abeval runtime install"):
        resolve_runtime(tmp_path, Path(sys.executable))


def test_external_process_uses_selected_interpreter_root_and_environment(tmp_path):
    runtime = complete_runtime(tmp_path / "upstream")
    output = tmp_path / "evidence"
    script = runtime.root / "probe.py"
    script.write_text("import os, pathlib; pathlib.Path(os.environ['EVIDENCE']).write_text(os.getcwd())")
    assert runtime.run([str(script)], environment={**os.environ, "EVIDENCE": str(output)}, timeout=10) == 0
    assert output.read_text() == str(runtime.root)
    project = tmp_path / "project"
    project.mkdir()
    assert runtime.run([str(script)], environment={**os.environ, "EVIDENCE": str(output)}, timeout=10, cwd=project) == 0
    assert output.read_text() == str(project)
    assert resolve_runtime(runtime.root, runtime.python) == runtime


def test_runtime_selection_preserves_virtualenv_python_symlink(tmp_path, monkeypatch):
    runtime = complete_runtime(tmp_path / "source")
    python = tmp_path / ".venv/bin/python"
    python.parent.mkdir(parents=True)
    python.symlink_to(sys.executable)
    monkeypatch.setenv("ABEVAL_AEH_ROOT", str(runtime.root))
    assert resolve_runtime().python == python


def test_failed_installation_is_retryable_and_existing_installation_is_preserved(tmp_path):
    destination = tmp_path / "external"
    with patch("subprocess.run", side_effect=subprocess.CalledProcessError(1, "git")):
        with pytest.raises(subprocess.CalledProcessError):
            install_runtime(destination)
    assert not destination.exists()
    destination.mkdir()
    sentinel = destination / "keep"
    sentinel.write_text("existing installation")
    with pytest.raises(FileExistsError):
        install_runtime(destination)
    assert sentinel.read_text() == "existing installation"


def test_managed_runtime_applies_patch_before_installing_dependencies(tmp_path):
    destination = tmp_path / "external"
    with patch("subprocess.run") as run, patch.object(AEHRuntime, "validate"):
        install_runtime(destination)
    commands = [call.args[0] for call in run.call_args_list]
    source = str(destination / "source")
    checkout = ["git", "-C", source, "checkout", "--detach", "FETCH_HEAD"]
    apply_patch = ["git", "-C", source, "apply", str(runtime_module.AEH_PATCH)]
    assert commands[commands.index(checkout) + 1] == apply_patch
    assert commands.index(apply_patch) < next(i for i, args in enumerate(commands) if "venv" in args)


def test_managed_runtime_cache_changes_with_patch_contents(tmp_path, monkeypatch):
    backport = tmp_path / "judge.patch"
    monkeypatch.setattr(runtime_module, "AEH_PATCH", backport)
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
    backport.write_text("original")
    original = runtime_module.default_installation()
    backport.write_text("revised")
    assert runtime_module.default_installation() != original


def test_runtime_check_suppresses_help_and_preserves_errors(tmp_path, capfd):
    runtime = complete_runtime(tmp_path)
    probe = "import sys; print('usage'); print('missing dependency', file=sys.stderr); sys.exit(1)"
    assert runtime.run(["-c", probe, "--help"], environment=None, timeout=10) == 1
    captured = capfd.readouterr()
    assert captured.out == ""
    assert captured.err.strip() == "missing dependency"
