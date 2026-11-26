"""Run static security scanners and keep their independent outcomes as report evidence."""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
from collections import Counter
from pathlib import Path

from abevalflow.results.run import StepResult

SCANNERS = ("skillsaw", "skillspector")
SKILLSPECTOR_SEVERITIES = ("critical", "high", "medium", "low")
SKILLSAW_RULES = (
    "security-invisible-unicode",
    "security-hidden-instructions",
    "security-encoded-payload",
    "security-dynamic-context",
    "content-embedded-secrets",
)


def _severity_summary(findings: list[dict], levels: tuple[str, ...]) -> dict:
    if not isinstance(findings, list):
        raise ValueError("Scanner findings must be a list")
    counts = Counter(str(finding["severity"]).lower() for finding in findings)
    if counts.keys() - set(levels):
        raise ValueError("Scanner report contains an unknown finding severity")
    return {
        "finding_count": len(findings),
        "severity": next((level for level in levels if counts[level]), None),
        "severity_counts": dict(counts),
    }


def _skillsaw_report(report: dict, skill: Path) -> tuple[str, dict]:
    stats = report["stats"]
    if stats["skills"] != [str(skill)] or not set(SKILLSAW_RULES).issubset(stats["rules_run"]):
        raise ValueError("Skillsaw did not find one skill and run the configured security rules")
    findings = report["violations"]
    if not isinstance(findings, list):
        raise ValueError("Skillsaw violations must be a list")
    findings = [finding for finding in findings if finding["rule_id"] in SKILLSAW_RULES]
    counts = Counter(finding["rule_id"] for finding in findings)
    reason = ", ".join(f"{rule}: {count}" for rule, count in sorted(counts.items()))
    return (
        reason or "No selected security rules reported findings",
        {
            "scanner_version": report["version"],
            "finding_counts": dict(counts),
            **_severity_summary(findings, ("error", "warning", "info")),
        },
    )


def _skillspector_report(report: dict, skill: Path) -> tuple[str, dict]:
    coverage = report["analysis_completeness"]
    if report["skill"]["source"] != str(skill):
        raise ValueError("SkillSpector report describes a different skill directory")
    if report["execution_successful"] is not True or report["metadata"]["llm_requested"] is not False:
        raise ValueError("SkillSpector did not complete a successful static scan")
    if coverage["is_complete"] is not True:
        reasons = sorted({exception["reason_code"] for exception in coverage.get("ledger_exceptions", [])})
        raise ValueError("SkillSpector coverage incomplete" + (f" ({', '.join(reasons)})" if reasons else ""))
    recommendation = report["risk_assessment"]["recommendation"]
    if recommendation not in {"SAFE", "CAUTION", "DO_NOT_INSTALL"}:
        raise ValueError("SkillSpector reported an unknown recommendation")
    score = report["risk_assessment"]["score"]
    if type(score) not in (int, float) or not 0 <= score <= 100:
        raise ValueError("SkillSpector risk score is outside the expected range")
    risk_severity = str(report["risk_assessment"]["severity"]).lower()
    if risk_severity not in SKILLSPECTOR_SEVERITIES:
        raise ValueError("SkillSpector reported an unknown risk severity")
    return (
        f"SkillSpector recommendation {recommendation}",
        {
            "scanner_version": report["metadata"]["skillspector_version"],
            "recommendation": recommendation,
            "risk_score": score,
            "risk_severity": risk_severity,
            "scanner_suppression_count": report["suppressed_count"],
            **_severity_summary(report["issues"], SKILLSPECTOR_SEVERITIES),
        },
    )


def scan_skill(scanner: str, skill: Path, reports: Path, timeout: int) -> StepResult:
    skill = skill.resolve()
    reports.mkdir(parents=True, exist_ok=True)
    output = reports / f"{scanner}.json"
    log = reports / f"{scanner}.log"
    try:
        with (
            tempfile.TemporaryDirectory(prefix=f"abeval-{scanner}-") as directory,
            output.open("w") as report_stream,
            log.open("w") as log_stream,
        ):
            env = {"PATH": os.environ.get("PATH", os.defpath), "HOME": directory}
            if scanner == "skillsaw":
                config = Path(directory) / "skillsaw.yaml"
                config.write_text('version: "0.23.0"\n')
                command = [
                    scanner,
                    "lint",
                    "--verbose",
                    "--format",
                    "json",
                    "--type",
                    "agentskills",
                    "--config",
                    str(config),
                    "--no-baseline",
                    "--no-custom-rules",
                    "--no-plugins",
                    *[arg for rule in SKILLSAW_RULES for arg in ("--rule", rule)],
                    str(skill),
                ]
                parse = _skillsaw_report
            else:
                command = [
                    scanner,
                    "scan",
                    "--no-llm",
                    "--format",
                    "json",
                    "--fail-on-incomplete",
                    "--",
                    str(skill),
                ]
                parse = _skillspector_report
            result = subprocess.run(
                command,
                cwd=directory,
                env=env,
                stdout=report_stream,
                stderr=log_stream,
                timeout=timeout,
            )
        if result.returncode not in (0, 1):
            raise ValueError(f"Scanner exited {result.returncode} before producing usable evidence")
        reason, details = parse(json.loads(output.read_text()), skill)
        return StepResult(
            name=scanner,
            tier=1,
            blocking=False,
            reason=reason,
            details=details,
            artifacts=[str(output), str(log)],
        )
    except (KeyError, TypeError, ValueError, OSError, subprocess.TimeoutExpired) as exc:
        if isinstance(exc, subprocess.TimeoutExpired):
            reason = f"Scanner timed out after {exc.timeout} seconds"
        elif isinstance(exc, FileNotFoundError):
            reason = "Scanner executable or JSON report is missing"
        elif type(exc) is ValueError:
            reason = str(exc)
        else:
            reason = f"Scanner execution or report failed ({type(exc).__name__})"
        return StepResult(
            name=scanner,
            tier=1,
            blocking=False,
            status="error",
            verdict="unavailable",
            reason=reason,
            artifacts=[str(output), str(log)],
        )
