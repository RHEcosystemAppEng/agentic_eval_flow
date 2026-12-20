"""Validation submission services."""

import json
import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from abevalflow.config.runtime import ConfigurationError, load_metadata
from abevalflow.execution.runtime import resolve_runtime
from abevalflow.results.diagnostics import exception_reason
from abevalflow.schemas import EvalEngine, SubmissionMetadata


@dataclass
class SubmissionValidation:
    errors: list[str]
    case_errors: list[str] = field(default_factory=list)
    case_count: int = 0
    profiles: dict[Path, dict] = field(default_factory=dict)


def _load_arm(path: Path, root: Path | None, python: Path | None) -> tuple[dict, bool]:
    """Resolve profiles in the selected AEH interpreter. Flat YAML also validates offline."""
    text = path.read_text()
    node = yaml.compose(text)
    if not isinstance(node, yaml.MappingNode):
        raise ValueError("must be a YAML mapping")
    if not any(key.value == "extends" for key, _ in node.value) and "!replace" not in text:
        data = yaml.safe_load(text)
        if isinstance(data.get("models"), str):
            # The upstream loader requires a model mapping.
            data["models"] = {"skill": data["models"]}
            return data, True
        return data, False

    runtime = resolve_runtime(root, python)
    # The staged verifier, MCP fixtures and CLI readers share one submission
    # directory. Avoid changing relative path semantics by moving a profile.
    command = """from pathlib import Path
import sys, yaml
from agent_eval.config import EvalConfig, load_raw
path = Path(sys.argv[1])
raw, chain = load_raw(path)
if any(Path(item).parent != path.parent for item in chain):
    raise ValueError("AEH profiles must share the submission directory")
EvalConfig.from_yaml(path)
print(yaml.safe_dump(raw, sort_keys=False))
"""
    result = subprocess.run(
        [str(runtime.python), "-c", command, str(path.resolve())],
        cwd=runtime.root,
        capture_output=True,
        text=True,
        timeout=30,
    )
    if result.returncode:
        raise ValueError("cannot resolve AEH profile (check base path, cycle, and config fields)")
    return yaml.safe_load(result.stdout), True


def _check_arm(eval_path: Path, data: dict) -> list[str]:
    errors: list[str] = []
    filename = eval_path.name

    models = data.get("models")
    if not models:
        errors.append(f"{filename}: 'models' section is required")
    elif isinstance(models, dict):
        if not models.get("skill"):
            errors.append(f"{filename}: 'models.skill' is required (e.g., 'claude-sonnet-4-5')")
    elif isinstance(models, str):
        pass
    else:
        errors.append(f"{filename}: 'models' must be a mapping or string")

    if not data.get("judges"):
        errors.append(f"{filename}: 'judges' section is required")

    return errors


def _check_aeh_plugin_dirs(submission_dir: Path, eval_path: Path, data: dict) -> list[str]:
    """Validate skill roots and intentional MCP-only plugin directories."""
    runner = data.get("runner") or {}
    if not isinstance(runner, dict):
        return [f"{eval_path.name}: runner must be a mapping"]
    plugin_dirs = runner.get("plugin_dirs") or []
    if not plugin_dirs:
        return []
    if not isinstance(plugin_dirs, list) or not all(isinstance(p, str) and p.strip() for p in plugin_dirs):
        return [f"{eval_path.name}: runner.plugin_dirs must be a list of paths"]

    errors: list[str] = []
    skill_name = data.get("skill")
    execution = data.get("execution") or {}
    if isinstance(execution, dict) and execution.get("skill"):
        skill_name = skill_name or execution.get("skill")
    for rel in plugin_dirs:
        root = submission_dir / str(rel)
        if not root.is_dir():
            if not skill_name and str(rel).rstrip("/").endswith("-mcp-only"):
                continue
            errors.append(
                f"{eval_path.name}: plugin_dirs entry '{rel}/' is missing "
                f"(required for Claude slash-skill /{skill_name or '…'})"
            )
            continue
        has_top = (root / "SKILL.md").is_file()
        has_nested = any((child / "SKILL.md").is_file() for child in root.iterdir() if child.is_dir())

        skills_sub = root / "skills"
        has_skills_sub = skills_sub.is_dir() and any(
            (child / "SKILL.md").is_file() for child in skills_sub.iterdir() if child.is_dir()
        )
        has_any_skill = has_top or has_nested or has_skills_sub
        is_mcp_only = not skill_name and not has_any_skill and (root / "mcps.json").is_file()
        if root.name.endswith("-mcp-only") and has_any_skill:
            errors.append(f"{eval_path.name}: MCP-only directory '{rel}' must not contain skills")
        elif not has_any_skill and not is_mcp_only:
            errors.append(
                f"{eval_path.name}: plugin_dirs '{rel}/' must contain SKILL.md (flat or nested "
                "skills/<name>/SKILL.md), or (with no execution.skill set) an mcps.json for an "
                "intentional MCP-only entry"
            )
        elif skill_name and not has_top:
            named = root / str(skill_name) / "SKILL.md"
            named_in_skills = root / "skills" / str(skill_name) / "SKILL.md"
            if not named.is_file() and not named_in_skills.is_file():
                errors.append(
                    f"{eval_path.name}: skill '{skill_name}' requires "
                    f"{rel}/{skill_name}/SKILL.md or {rel}/skills/{skill_name}/SKILL.md"
                )
    return errors


def _check_mock_mcp_servers(submission_dir: Path, eval_path: Path, data: dict) -> list[str]:
    """Validate the per-case stdio mock MCP convention.

    For every ``cases/<case>/mock-mcps/<server>/fixture.json``:
    - fixture.json must be valid JSON shaped ``{"sequence": [...]}`` (the
      shape generic-mock-mcp-server's ``--strategy fixtures`` expects).
    - a matching shared ``submissions/<plugin>/mcp-servers/<server>/
      schema.json`` must exist (sibling of this submission_dir's parent --
      shared across every skill submitted under that plugin, NOT the real
      ``<plugin>/`` source tree) and be valid JSON.

    See abevalflow.harbor_extensions.aeh_task_enrichment's docstring for
    why schema is plugin-shared while fixtures are per-case.
    """
    dataset = data.get("dataset") or {}
    dataset_rel = "cases"
    if isinstance(dataset, dict):
        dataset_rel = str(dataset.get("path") or "cases").strip() or "cases"

    cases_root = submission_dir / dataset_rel
    if not cases_root.is_dir():
        return []

    mcp_schema_root = submission_dir.parent / "mcp-servers"
    errors: list[str] = []
    schema_cache: dict[str, bool] = {}

    for case_dir in sorted(p for p in cases_root.iterdir() if p.is_dir()):
        mock_mcps_dir = case_dir / "mock-mcps"
        if not mock_mcps_dir.is_dir():
            continue
        for server_dir in sorted(p for p in mock_mcps_dir.iterdir() if p.is_dir()):
            server = server_dir.name
            fixture_path = server_dir / "fixture.json"
            rel = fixture_path.relative_to(submission_dir)
            if not fixture_path.is_file():
                errors.append(f"{rel}: mock-mcps/{server}/ must contain fixture.json")
                continue
            try:
                fixture_data = json.loads(fixture_path.read_text())
            except json.JSONDecodeError as exc:
                errors.append(f"{rel}: invalid JSON: {exc}")
                continue
            if not isinstance(fixture_data, dict) or not isinstance(fixture_data.get("sequence"), list):
                errors.append(f'{rel}: must be a JSON object with a "sequence" list')

            if server not in schema_cache:
                schema_path = mcp_schema_root / server / "schema.json"
                if not schema_path.is_file():
                    errors.append(
                        f"cases/*/mock-mcps/{server}/ requires a shared schema.json at "
                        f"{schema_path} (plugin-shared, sibling of this submission's own directory)"
                    )
                    schema_cache[server] = False
                else:
                    try:
                        json.loads(schema_path.read_text())
                        schema_cache[server] = True
                    except json.JSONDecodeError as exc:
                        errors.append(f"{schema_path}: invalid JSON: {exc}")
                        schema_cache[server] = False

    return errors


def _check_aeh_tool_interception(submission_dir: Path, eval_path: Path, data: dict) -> list[str]:
    """Validate inputs.tools / permissions / tool_handlers.yaml for Harbor MCP hooks.

    When ``inputs.tools`` is declared, each entry needs ``match``, and a
    submission-level ``tool_handlers.yaml`` is required so OpenShift Harbor
    trials get reliable PreToolUse patterns (heuristic fallback is weak).
    """
    errors: list[str] = []
    filename = eval_path.name

    permissions = data.get("permissions")
    if permissions is not None:
        if not isinstance(permissions, dict):
            errors.append(f"{filename}: 'permissions' must be a mapping with allow/deny lists")
        else:
            for key in ("allow", "deny"):
                if key in permissions and not isinstance(permissions[key], list):
                    errors.append(f"{filename}: permissions.{key} must be a list")

    inputs = data.get("inputs")
    if inputs is None:
        return errors
    if not isinstance(inputs, dict):
        errors.append(f"{filename}: 'inputs' must be a mapping")
        return errors

    tools = inputs.get("tools")
    if tools is None:
        return errors
    if not isinstance(tools, list):
        errors.append(f"{filename}: inputs.tools must be a list")
        return errors

    for i, entry in enumerate(tools):
        if not isinstance(entry, dict):
            errors.append(f"{filename}: inputs.tools[{i}] must be a mapping")
            continue
        if not str(entry.get("match") or "").strip():
            errors.append(f"{filename}: inputs.tools[{i}] requires a non-empty 'match' field")

    handlers = submission_dir / "tool_handlers.yaml"
    if tools and not handlers.is_file():
        errors.append(
            f"{filename}: inputs.tools is set but tool_handlers.yaml is missing "
            f"next to {filename} (required for reliable Harbor tool/MCP interception)"
        )
    elif handlers.is_file():
        try:
            handlers_data = yaml.safe_load(handlers.read_text())
        except yaml.YAMLError as exc:
            errors.append(f"tool_handlers.yaml is not valid YAML: {exception_reason(exc)}")
        else:
            if handlers_data is not None and not isinstance(handlers_data, (dict, list)):
                errors.append("tool_handlers.yaml must be a YAML mapping or list")

    return errors


def _check_aeh_cases(submission_dir: Path) -> tuple[list[str], int]:
    """Validate cases/ directory exists with at least one case.

    Each case directory must contain:
    - input.yaml (required)
    - annotations.yaml (optional)
    """
    cases_dir = submission_dir / "cases"
    if not cases_dir.is_dir():
        return ["cases/ directory is required for AEH evaluation"], 0

    case_dirs = [d for d in cases_dir.iterdir() if d.is_dir()]
    if not case_dirs:
        return ["cases/ must contain at least one case directory (e.g., cases/case-001/)"], 0

    errors: list[str] = []
    for case_dir in sorted(case_dirs):
        rel = case_dir.relative_to(submission_dir)
        input_path = case_dir / "input.yaml"
        if not input_path.is_file():
            errors.append(f"{rel}: missing required input.yaml")
            continue

        try:
            data = yaml.safe_load(input_path.read_text())
        except yaml.YAMLError as exc:
            errors.append(f"{rel}/input.yaml: invalid YAML: {exception_reason(exc)}")
            continue

        if not isinstance(data, dict):
            errors.append(f"{rel}/input.yaml: must be a YAML mapping")

    return errors, len(case_dirs)


def _check_aeh_pairwise_contract(eval_path: Path, submission_dir: Path, data: dict) -> list[str]:
    """Validate the same comparison prompt AEH will select for --judge pairwise."""
    errors = []
    outputs = data.get("outputs") or []
    if not isinstance(outputs, list) or not any(
        (isinstance(output, dict) and output.get("path")) or (isinstance(output, str) and output.strip())
        for output in outputs
    ):
        errors.append(f"{eval_path.name}: pairwise mode requires outputs: with at least one path")

    judges = data.get("judges") or []
    if isinstance(judges, dict):
        judges = [dict(item, name=name) for name, item in judges.items() if isinstance(item, dict)]
    candidates = [item for item in judges if isinstance(item, dict)] if isinstance(judges, list) else []
    judge = next((j for j in candidates if j.get("name") == "pairwise"), None)
    if judge is None:
        judge = next((j for j in candidates if j.get("prompt") or j.get("prompt_file")), None)
    if not judge or judge.get("type", "llm") != "llm":
        return [*errors, f"{eval_path.name}: pairwise mode requires a 'pairwise' LLM judge or a prompt judge"]

    prompt = judge.get("prompt")
    if not prompt and judge.get("prompt_file"):
        source = submission_dir / str(judge["prompt_file"])
        if not source.is_file() or not source.resolve().is_relative_to(submission_dir.resolve()):
            return [*errors, f"{eval_path.name}: comparison prompt_file must be a file in the submission"]
        prompt = source.read_text()
    if not isinstance(prompt, str) or not prompt.strip():
        errors.append(f"{eval_path.name}: comparison judge requires a prompt or prompt_file")
    elif not re.search(r"{{-?\s*annotations\b", prompt) and any(
        p.read_text().strip() for p in submission_dir.glob("cases/*/annotations.yaml") if p.is_file()
    ):
        errors.append(
            f"{eval_path.name}: the pairwise judge's prompt does not reference '{{{{ annotations }}}}' "
            "for cases with ground truth"
        )
    return errors


def validate_submission(
    submission_dir: Path,
    eval_engine: EvalEngine = EvalEngine.AEH,
    aeh_mode: str | None = None,
    aeh_control_config: str | None = None,
    aeh_treatment_config: str | None = None,
) -> list[str]:
    """Validate a standalone submission with the same mode resolution as a run."""
    if eval_engine != EvalEngine.AEH:
        return [f"Unsupported evaluation engine: {eval_engine}; expected aeh"]
    try:
        metadata = load_metadata(submission_dir, aeh_mode)
    except ConfigurationError as exc:
        return [str(exc)]
    if aeh_control_config is not None:
        metadata.aeh_control_config = aeh_control_config
    if aeh_treatment_config is not None:
        metadata.aeh_treatment_config = aeh_treatment_config
    return validate_submission_report(submission_dir, metadata).errors


def validate_submission_report(
    submission_dir: Path,
    metadata: SubmissionMetadata,
    *,
    aeh_root: Path | None = None,
    aeh_python: Path | None = None,
) -> SubmissionValidation:
    """Validate the resolved submission and record case-input evidence independently."""
    errors: list[str] = []
    case_errors, case_count = _check_aeh_cases(submission_dir)
    profiles = {}
    pairwise = metadata.aeh_mode == "pairwise"
    filenames = metadata.evaluation_files
    if pairwise and (submission_dir / filenames[0]).resolve() == (submission_dir / filenames[1]).resolve():
        errors.append("AEH pairwise: control and treatment must use different files")
    checked_datasets = set()
    for filename in filenames:
        path = submission_dir / filename
        if not path.is_file():
            errors.append(
                f"AEH pairwise: missing {filename}" if pairwise else "eval.yaml is required for AEH evaluation"
            )
            continue
        if path.resolve().parent != submission_dir.resolve() or path.is_symlink():
            errors.append(f"{filename}: config must be a regular file in the submission directory")
            continue
        try:
            data, profile = _load_arm(path, aeh_root, aeh_python)
        except yaml.YAMLError as exc:
            errors.append(f"{filename} is not valid YAML: {exception_reason(exc)}")
            continue
        except (ValueError, OSError, subprocess.TimeoutExpired) as exc:
            errors.append(f"{filename}: {exc}")
            continue
        if profile:
            profiles[path] = data
        errors.extend(_check_arm(path, data))
        errors.extend(_check_aeh_plugin_dirs(submission_dir, path, data))
        errors.extend(_check_aeh_tool_interception(submission_dir, path, data))
        dataset = data.get("dataset") or {}
        if not isinstance(dataset, dict):
            errors.append(f"{filename}: dataset must be a mapping")
        elif (root := str(dataset.get("path") or "cases")) not in checked_datasets:
            checked_datasets.add(root)
            errors.extend(_check_mock_mcp_servers(submission_dir, path, data))
        if pairwise and filename == metadata.aeh_treatment_config:
            errors.extend(_check_aeh_pairwise_contract(path, submission_dir, data))
        execution = data.get("execution") or {}
        skill = data.get("skill") or (execution.get("skill") if isinstance(execution, dict) else None)
        if skill and skill != metadata.name:
            errors.append(f"{filename}: skill '{skill}' must match metadata.name '{metadata.name}'")
    errors.extend(case_errors)
    return SubmissionValidation(errors, case_errors, case_count, profiles)
