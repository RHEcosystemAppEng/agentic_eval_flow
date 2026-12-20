"""Add marketplace inputs to AEH-generated Harbor task packages."""

import json
import shutil
import tomllib
from pathlib import Path

import tomli_w
import yaml

from abevalflow.execution.mcp import fixture_servers, stage_fixture_servers


def _stage_annotations(annotations_src: Path, annotation_dir: Path) -> None:
    """Keep annotations and any referenced case files outside the agent workspace."""
    if not annotations_src.is_file():
        return
    annotation_dir.mkdir(parents=True, exist_ok=True)
    shutil.copy2(annotations_src, annotation_dir / "annotations.yaml")
    annotations = yaml.safe_load(annotations_src.read_text()) or {}
    for value in annotations.values() if isinstance(annotations, dict) else ():
        if (
            isinstance(value, str)
            and len(value) <= 255
            and value == value.strip()
            and not any(character in value for character in ("\n", "\r", "\x00"))
        ):
            try:
                reference = (annotations_src.parent / value).resolve()
                is_reference = reference.is_relative_to(annotations_src.parent.resolve()) and reference.is_file()
            except (ValueError, OSError):
                continue
            if is_reference:
                destination = annotation_dir / value
                destination.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(reference, destination)


def _legacy_skill_root(plugins: list[Path]) -> Path | None:
    """AEH passes standard plugin skills to Harbor. Only direct skill paths need staging."""
    for root in plugins:
        if not root.is_dir() or (root / "skills").is_dir() or (root / ".claude-plugin/plugin.json").is_file():
            continue
        if (root / "SKILL.md").is_file() or any(root.glob("*/SKILL.md")):
            return root
    return None


def enrich_harbor_tasks(
    tasks_dir: Path,
    *,
    config_path: Path,
    skill_model: str | None = None,
    runtime_env: dict[str, str] | None = None,
    raw: dict | None = None,
) -> int:
    """Add verifier-only context and fixture-backed MCP servers to each task."""
    if not tasks_dir.is_dir():
        return 0
    if raw is None:
        raw = yaml.safe_load(config_path.read_text()) or {}
    submission = config_path.parent
    cases = submission / ((raw.get("dataset") or {}).get("path") or "cases")
    runner = raw.get("runner") or {}
    plugins = [(submission / rel).resolve() for rel in runner.get("plugin_dirs") or []]
    names = fixture_servers(cases, plugins)
    legacy = _legacy_skill_root(plugins)
    native_skills = any((root / "skills").is_dir() for root in plugins)
    schemas = submission.parent / "mcp-servers"
    handlers = submission / "tool_handlers.yaml"
    updated = 0
    for path in sorted(tasks_dir.glob("*/task.toml")):
        task = path.parent
        case = cases / task.name
        env = task / "environment"
        env.mkdir(exist_ok=True)
        config = tomllib.loads(path.read_text())
        environment = config.setdefault("environment", {})
        workdir = environment.get("workdir", "/workspace")
        if runtime_env:
            environment.setdefault("env", {}).update(runtime_env)
        environment["mcp_servers"] = stage_fixture_servers(env, case, schemas, names, workdir)

        # OpenShift runs as an arbitrary UID that cannot create Harbor's /runtime/skills.
        if legacy:
            environment["skills_dir"] = f"{workdir}/skills"
            target = env / "skills"
            if (legacy / "SKILL.md").is_file():
                target /= legacy.name
            shutil.copytree(legacy, target, dirs_exist_ok=True)
        elif native_skills:
            environment.setdefault("skills_dir", f"{workdir}/skills")
        if handlers.is_file() and not (env / handlers.name).exists():
            shutil.copy2(handlers, env / handlers.name)

        tests = task / "tests"
        _stage_annotations(case / "annotations.yaml", tests / "cases" / Path(workdir).name)
        bundled = tests / "eval.yaml"
        if bundled.is_file():
            cfg = yaml.safe_load(bundled.read_text()) or {}
            cfg.setdefault("dataset", {})["path"] = "cases"
            models = cfg.get("models") or {}
            if skill_model:
                models["skill"] = skill_model
                cfg["models"] = models
            agent_model = models.get("skill") or ""
            if (
                runner.get("type") == "claude-code"
                and runner.get("effort")
                and agent_model.startswith(("anthropic/rits/", "anthropic:/rits/"))
            ):
                environment.setdefault("env", {})["CLAUDE_CODE_EXTRA_BODY"] = json.dumps(
                    {"reasoning_effort": runner["effort"]}
                )
            bundled.write_text(yaml.safe_dump(cfg, sort_keys=False, allow_unicode=True))
        path.write_text(tomli_w.dumps(config))
        updated += 1
    return updated
