"""Scorecard gate records shared by workflow reports and evidence exports."""

from __future__ import annotations

from datetime import UTC, datetime
from enum import StrEnum
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, Field

from abevalflow.scoring import score_scan_findings

if TYPE_CHECKING:
    from abevalflow.results.run import StepResult
    from abevalflow.schemas import GatePolicy

TOOLS = {"security": "cisco", "quality": "skillmd-quality", "submission-review": "llm-review", "evaluate": "aeh"}


class GateType(StrEnum):
    """Type of gate in the unified scorecard."""

    VALIDATION = "validation"
    ENGINE = "engine"
    SECURITY = "security"
    QUALITY = "quality"
    BEHAVIORAL = "behavioral"


class GateMode(StrEnum):
    """Gate enforcement mode."""

    DISABLED = "disabled"
    WARN = "warn"
    BLOCK = "block"


class Severity(StrEnum):
    """Finding severity levels."""

    CRITICAL = "critical"
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"
    INFO = "info"


class Finding(BaseModel):
    """A single finding from a gate evaluation.

    Findings represent issues, warnings, or informational notes discovered
    during gate evaluation. Used by security and quality gates primarily.
    """

    severity: Severity = Field(description="Severity level of the finding")
    message: str = Field(description="Human-readable description of the finding")
    location: str | None = Field(
        default=None,
        description="File path or location where the finding was detected",
    )
    rule_id: str | None = Field(
        default=None,
        description="Identifier of the rule that triggered this finding",
    )
    details: dict[str, Any] | None = Field(
        default=None,
        description="Additional structured details about the finding",
    )


class GateResult(BaseModel):
    """A gate category and the implementation that produced its evidence."""

    gate_type: GateType = Field(description="Type of gate: validation, engine, security, or quality")
    gate_name: str = Field(description="Category name of the gate (e.g., 'evaluation', 'security', 'quality')")
    policy_key: str | None = Field(
        default=None,
        description="Implementation name for policy lookup (e.g., 'harbor', 'cisco'). "
        "Falls back to gate_name if not set.",
    )
    passed: bool = Field(description="Whether the gate passed based on its internal criteria")
    score: float = Field(
        ge=0.0,
        le=1.0,
        description="Normalized score from 0.0 (worst) to 1.0 (best)",
    )
    mode: GateMode = Field(
        default=GateMode.WARN,
        description="Enforcement mode that was applied to this gate",
    )
    threshold: float | None = Field(
        default=None,
        description="Threshold that was used to determine pass/fail (if applicable)",
    )
    findings: list[Finding] = Field(
        default_factory=list,
        description="List of findings from the gate evaluation",
    )
    details: dict[str, Any] = Field(
        default_factory=dict,
        description="Details and evidence supplied by this gate.",
    )
    message: str | None = Field(
        default=None,
        description="Human-readable summary of the gate result",
    )
    evaluated_at: datetime = Field(
        default_factory=lambda: datetime.now(UTC),
        description="Timestamp when the gate was evaluated",
    )

    def get_policy_key(self) -> str:
        """Get the key used for policy lookup.

        Returns policy_key if set, otherwise falls back to gate_name.
        """
        return self.policy_key or self.gate_name


def gate_category(name: str) -> str:
    if name in {"structure", "submission"}:
        return "validation"
    return {"security": "security", "evaluate": "evaluation"}.get(name, "quality")


def step_gate(step: StepResult, policy: GatePolicy) -> GateResult:
    """Map a workflow step to a gate. Completed evaluations use the full AEH report."""
    category = gate_category(step.name)
    completed = step.status == "completed"
    details = {
        **step.details,
        "execution_status": step.status,
        "evidence_complete": completed and step.details.get("evidence_complete", True),
    }
    if step.name in {"security", "quality"}:
        score, details["scoring"] = score_scan_findings(
            details.get("findings", []), evidence_complete=details["evidence_complete"]
        )
    elif step.name in {"skill-review", "submission-review"}:
        score = details.get("overall_score")
    else:
        score = float(step.verdict == "pass") if completed else None
    if score is None:
        details["scoring_unavailable"] = True
    mode = GateMode.BLOCK if step.blocking else GateMode.WARN
    if step.name == "submission-review":
        mode = policy.get_gate_policy("quality").mode
    return GateResult(
        gate_type=GateType.ENGINE if category == "evaluation" else GateType(category),
        gate_name=category,
        policy_key=TOOLS.get(step.name, step.name),
        passed=completed and step.verdict in {"pass", "warn"},
        score=0.0 if score is None else score,
        mode=mode,
        message=step.reason,
        findings=[
            Finding(
                severity=Severity(str(f.get("severity", "info")).lower()),
                message=str(f.get("message") or f.get("description") or f.get("title") or "Scanner finding"),
                rule_id=str(f.get("rule_id") or f.get("id") or "scanner"),
                location=str(f.get("file_path") or f.get("location") or ""),
                details=f,
            )
            for f in step.details.get("findings", [])
        ],
        details=details,
    )
