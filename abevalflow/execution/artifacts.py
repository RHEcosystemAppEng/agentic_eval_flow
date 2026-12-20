"""AEH run naming, output discovery, and trial artifact collection."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import yaml


def eval_dir_name(config_path: Path, fallback: str | None = None) -> str:
    """Resolve the AEH output leaf from execution.skill, skill, name, or an explicit fallback."""
    fallback_name = fallback or config_path.stem
    try:
        raw = yaml.safe_load(config_path.read_text()) or {}
    except (OSError, yaml.YAMLError):
        return fallback_name
    if not isinstance(raw, dict):
        return fallback_name

    exec_block = raw.get("execution") if isinstance(raw.get("execution"), dict) else {}
    skill = str(exec_block.get("skill") or "").strip() or str(raw.get("skill") or "").strip()
    if skill and Path(skill).name == skill and skill != "..":
        return skill

    name = str(raw.get("name") or "").strip()
    if name and name not in {config_path.stem, "eval"}:
        sanitized = name.lower().replace(" ", "-")
        sanitized = "".join(c for c in sanitized if c.isalnum() or c in "._-")
        if sanitized and sanitized not in {".", ".."}:
            return sanitized

    return fallback_name


def _output_paths_from_config(config: Path) -> list[str]:
    """Read outputs[].path from eval.yaml (default: ['output'])."""
    try:
        raw = yaml.safe_load(config.read_text()) or {}
    except (OSError, yaml.YAMLError):
        return ["output"]
    paths: list[str] = []
    for out in raw.get("outputs") or []:
        if isinstance(out, dict) and out.get("path"):
            paths.append(str(out["path"]).strip().strip("/"))
        elif isinstance(out, str) and out.strip():
            paths.append(out.strip().strip("/"))
    return paths or ["output"]


def _case_id_from_trial_dir(trial_dir: Path) -> str:
    """Use Harbor's full task name when its trial directory is shortened."""
    result = trial_dir / "result.json"
    if result.is_file():
        try:
            data = json.loads(result.read_text())
            task_name = data.get("task_name") if isinstance(data, dict) else None
            if isinstance(task_name, str):
                case_id = Path(task_name).name
                if case_id not in {"", ".", ".."}:
                    return case_id
        except (OSError, ValueError):
            pass
    return trial_dir.name.rsplit("__", 1)[0]


def _iter_harbor_trial_dirs(jobs_dir: Path | None) -> list[Path]:
    """Return trial directories from the newest Harbor job under jobs_dir."""
    if jobs_dir is None or not jobs_dir.is_dir():
        return []
    job = max((d for d in jobs_dir.iterdir() if d.is_dir()), key=lambda d: d.stat().st_mtime, default=None)
    return (
        []
        if job is None
        else [
            p
            for p in job.iterdir()
            if p.is_dir() and ((p / "verifier").is_dir() or (p / "result.json").is_file() or (p / "steps").is_dir())
        ]
    )


def _final_agent_response(trial_dir: Path) -> str:
    """Extract user-facing text without copying prompts, tool output, or thinking."""
    agent_dir = trial_dir / "agent"
    if agent_dir.is_symlink():
        return ""
    for name in ("claude-code.txt", "codex.txt"):
        path = agent_dir / name
        if not path.is_file() or path.is_symlink():
            continue
        response = ""
        with path.open(encoding="utf-8", errors="replace") as stream:
            for line in stream:
                try:
                    event = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if not isinstance(event, dict):
                    continue
                if name == "claude-code.txt" and event.get("type") == "result":
                    value = event.get("result")
                    response = value.strip() if isinstance(value, str) and not event.get("is_error") else ""
                elif name == "codex.txt" and event.get("type") == "item.completed":
                    item = event.get("item")
                    if isinstance(item, dict) and item.get("type") == "agent_message":
                        value = item.get("text")
                        if isinstance(value, str) and value.strip():
                            response = value.strip()
        if response:
            return response
    return ""


def _skip_links(directory: str, names: list[str]) -> set[str]:
    return {name for name in names if (Path(directory) / name).is_symlink()}


def materialize_aeh_case_outputs(
    config: Path,
    output_dir: Path,
    jobs_dir: Path | None = None,
    tasks_dir: Path | None = None,
) -> int:
    """Stage Harbor artifacts and the final response under each case directory.

    Preserve generated task IDs even when a trial produces no evidence, so
    comparison can report the missing case.

    Returns:
        Number of distinct cases with copied verifier artifacts.
    """
    output_paths = _output_paths_from_config(config)
    native = (output_dir / "summary.yaml").is_file()
    cases_dir = output_dir / "cases"
    if cases_dir.is_symlink():
        raise ValueError("AEH cases directory must not be a symlink")
    if tasks_dir is not None:
        for task in tasks_dir.glob("*/task.toml"):
            (cases_dir / task.parent.name).mkdir(parents=True, exist_ok=True)

    materialized: set[str] = set()

    for trial in _iter_harbor_trial_dirs(jobs_dir):
        case_id = _case_id_from_trial_dir(trial)
        case_dir = cases_dir / case_id
        if case_id in {"", ".", ".."} or case_dir.is_symlink() or trial.is_symlink():
            continue
        case_dir.mkdir(parents=True, exist_ok=True)
        response_path = case_dir / ".abeval-final-response.txt"
        response = _final_agent_response(trial)
        if response and not response_path.is_symlink():
            response_path.write_text(response + "\n", encoding="utf-8")
        else:
            response_path.unlink(missing_ok=True)

        # AEH already copied declared files and directories, including the
        # final version produced by multi-step jobs. Fill legacy gaps only.
        for out_path in output_paths:
            dst = case_dir / out_path
            relative = Path(out_path)
            if not relative.parts or ".." in relative.parts or dst.resolve() != case_dir.resolve() / relative:
                continue
            if dst.exists():
                if native:
                    materialized.add(case_id)
                    continue
                if dst.is_dir():
                    shutil.rmtree(dst)
                else:
                    dst.unlink()
            src = trial / "verifier" / out_path
            if not src.exists():
                src = trial / "verifier/artifacts"
            if not src.exists() or src.is_symlink() or not src.resolve().is_relative_to(trial.resolve()):
                continue
            dst.parent.mkdir(parents=True, exist_ok=True)
            if src.is_dir():
                shutil.copytree(src, dst, ignore=_skip_links)
            elif src.is_file():
                shutil.copy2(src, dst)
            materialized.add(case_id)
    return len(materialized)
