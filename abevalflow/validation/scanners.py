"""External scanner execution with separate runtime and finding outcomes."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import sysconfig
from collections import Counter
from pathlib import Path

from abevalflow.results.diagnostics import exception_reason
from abevalflow.results.run import StepResult


def local_scanner_executable(command: str) -> str:
    """Find bundled scanner entrypoints even when a tool install exposes only abeval."""
    if command == "python3":
        return sys.executable
    if command in {"skill-scanner", "harness-eval"}:
        installed = shutil.which(command, path=sysconfig.get_path("scripts"))
        if installed:
            return installed
    return command


def execute_scanner(
    name: str,
    command: list[str],
    outputs: list[Path],
    log: Path,
    timeout: int,
) -> StepResult:
    """Execute a scanner and require valid, structured evidence before accepting its verdict."""
    log.parent.mkdir(parents=True, exist_ok=True)
    for path in outputs:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.unlink(missing_ok=True)
    exit_code = None
    try:
        with log.open("w") as stream:
            process = subprocess.run(command, stdout=stream, stderr=subprocess.STDOUT, timeout=timeout, check=False)
        exit_code = process.returncode
        if exit_code not in (0, 1):
            return StepResult(
                name=name,
                tier=1,
                status="error",
                verdict="unavailable",
                reason=f"Scanner exited {exit_code} before producing usable evidence",
                artifacts=[str(log)],
                details={"exit_code": exit_code},
            )
        payloads = [json.loads(path.read_text()) for path in outputs]
        if any(not isinstance(payload, dict) or not isinstance(payload.get("findings"), list) for payload in payloads):
            raise ValueError("Scanner output must contain a findings array")
        findings = [f for payload in payloads for f in payload["findings"]]
        if any(not isinstance(f, dict) for f in findings):
            raise ValueError("Scanner findings must be JSON objects")
        if any(
            str(f.get("severity", "info")).lower() not in {"info", "low", "medium", "high", "critical"}
            for f in findings
        ):
            raise ValueError("Scanner findings contain an unsupported severity")
        high = any(str(f.get("severity", "")).lower() in {"high", "critical"} for f in findings)
        if exit_code == 1 and not findings:
            raise ValueError("Scanner exited 1 without findings")
        counts = Counter(str(f.get("severity", "info")).lower() for f in findings)
        rules = sorted({str(f.get("rule_id") or f.get("id") or "unknown") for f in findings})
        reason = f"{len(findings)} finding(s)"
        if findings:
            reason += f" ({', '.join(f'{n} {severity}' for severity, n in sorted(counts.items()))})"
            reason += f"; rules {', '.join(rules[:5])}"
        return StepResult(
            name=name,
            tier=1,
            verdict="fail" if high else ("warn" if findings else "pass"),
            reason=reason,
            artifacts=[str(p) for p in outputs] + [str(log)],
            details={
                "findings": findings,
                "exit_code": exit_code,
                "scanner_metadata": {
                    path.name: payload["metadata"]
                    for path, payload in zip(outputs, payloads, strict=True)
                    if name == "quality" and isinstance(payload.get("metadata"), dict)
                },
                "analyzers_used": payloads[0].get("analyzers_used", []) if name == "security" and payloads else [],
            },
        )
    except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
        reason = str(exc) if type(exc) is ValueError else exception_reason(exc)
        if exit_code is not None:
            reason = f"Scanner exited {exit_code}; {reason}"
        return StepResult(name=name, tier=1, status="error", verdict="unavailable", reason=reason, artifacts=[str(log)])


def scanner_command(config, name: str, command: list[str]) -> list[str]:
    """Select native scanner execution or an isolated, pinned scanner container."""
    import os

    if config.scanner_runtime == "local":
        return [local_scanner_executable(command[0]), *command[1:]]
    image = config.security_image if name == "security" else config.quality_image
    if not image:
        raise ValueError(f"Container scanning requires a {name} image")
    source = config.output / "source"
    reports = config.output / "reports"
    reports.mkdir(parents=True, exist_ok=True)
    translated = [part.replace(str(source), "/source").replace(str(reports), "/reports") for part in command]
    runtime = [
        config.scanner_runtime,
        "run",
        "--rm",
        "--network=none",
        "--user",
        f"{os.getuid()}:{os.getgid()}",
        "-e",
        "HOME=/tmp",
        "-v",
        f"{source}:/source:ro",
        "-v",
        f"{reports}:/reports:rw",
    ]
    if config.scanner_runtime == "podman":
        runtime += ["--userns=keep-id"]
    return runtime + [image] + translated
