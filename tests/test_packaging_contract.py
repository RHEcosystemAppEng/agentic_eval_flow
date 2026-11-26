"""Application boundaries and pinned upstream resource consistency."""

import ast
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_cli_is_the_only_application_entrypoint():
    assert not (ROOT / "scripts").exists()
    assert not (ROOT / "abevalflow/cli/compat").exists()
    project = tomllib.loads((ROOT / "pyproject.toml").read_text())
    assert project["project"]["scripts"] == {"abeval": "abevalflow.cli.main:main"}


def test_application_services_do_not_import_scripts_or_cli():
    for path in (ROOT / "abevalflow").rglob("*.py"):
        if "cli" in path.parts or path.name == "__main__.py":
            continue
        tree = ast.parse(path.read_text())
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                assert not (node.module or "").startswith(("scripts", "abevalflow.cli")), path


def test_external_aeh_installations_use_the_same_pin_and_patch():
    from abevalflow.execution.runtime import AEH_PATCH, AEH_REVISION

    project = tomllib.loads((ROOT / "pyproject.toml").read_text())
    assert not any("agent-eval-harness" in d for d in project["project"]["optional-dependencies"]["runner"])
    patch = AEH_PATCH.relative_to(ROOT).as_posix()
    for image in ("aeh-trial", "agent-eval-harness"):
        containerfile = (ROOT / "containers" / image / "Containerfile").read_text()
        assert AEH_REVISION in containerfile
        assert f"COPY {patch} /tmp/aeh-judge.patch" in containerfile
        assert "apply /tmp/aeh-judge.patch" in containerfile
    assert AEH_PATCH.is_file()
    assert not (ROOT / "abevalflow/_vendor").exists()
