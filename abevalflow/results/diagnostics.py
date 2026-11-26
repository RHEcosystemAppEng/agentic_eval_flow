"""Short diagnostics for task logs and evidence manifests."""

import json
import subprocess
import traceback
from pathlib import Path

from pydantic import ValidationError
from yaml import MarkedYAMLError


class EvidenceError(ValueError):
    """An expected problem with a local evaluation artifact or its identity."""


def one_line(message: str, limit: int = 600) -> str:
    value = " ".join(message.split())
    return value if len(value) <= limit else value[: limit - 3] + "..."


def exception_reason(exc: Exception) -> str:
    """Expose actionable fields without dumping exception input, credentials, or SDK responses."""
    from abevalflow.compass_facts import UnresolvedEnvVarError
    from abevalflow.config.runtime import ConfigurationError
    from abevalflow.execution.base import RunnerError
    from abevalflow.execution.cleanup import CleanupError
    from abevalflow.execution.harbor import EvaluationTimeout
    from abevalflow.execution.runtime import RuntimeUnavailable

    kind = type(exc).__name__
    if isinstance(
        exc,
        (
            ConfigurationError,
            RunnerError,
            CleanupError,
            EvaluationTimeout,
            RuntimeUnavailable,
            UnresolvedEnvVarError,
            EvidenceError,
        ),
    ):
        return f"{kind}: {one_line(str(exc))}"
    if isinstance(exc, ValidationError):
        fields = ", ".join(".".join(map(str, error["loc"])) for error in exc.errors(include_input=False))
        return f"{kind}: invalid fields {one_line(fields)}"
    if isinstance(exc, json.JSONDecodeError):
        return f"{kind}: {exc.msg} (line {exc.lineno}, column {exc.colno})"
    if isinstance(exc, MarkedYAMLError) and exc.problem_mark:
        return f"{kind} (line {exc.problem_mark.line + 1}, column {exc.problem_mark.column + 1})"
    if isinstance(exc, subprocess.TimeoutExpired):
        return f"{kind}: command timed out after {exc.timeout} seconds"
    if isinstance(exc, OSError) and exc.strerror:
        return f"{kind}: {exc.strerror}" + (f" ({Path(exc.filename).name})" if exc.filename else "")
    frames = traceback.extract_tb(exc.__traceback__)
    if frames:
        frame = frames[-1]
        return f"{kind} at {Path(frame.filename).name}:{frame.lineno} in {frame.name}"
    return kind
