"""Certification level computation for skill submissions.

Defines three certification levels (Foundational, Trusted, Certified) based on
which checks pass. Each level has required checks that must all pass for the
level to be achieved.

Levels are hierarchical: Certified requires Trusted, Trusted requires Foundational.

Profiles can be loaded from abevalflow/config/certification_profiles.yaml to provide
the skill certification profile.
"""

from __future__ import annotations

import logging
from enum import StrEnum
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, Field, computed_field

from abevalflow.gates.base import GateResult, GateType
from abevalflow.schemas import CertificationPolicy

logger = logging.getLogger(__name__)

# Default path for certification profiles configuration
DEFAULT_PROFILES_PATH = Path(__file__).parent / "config" / "certification_profiles.yaml"


class CertificationLevel(StrEnum):
    """Certification levels in ascending order of rigor."""

    NONE = "none"
    FOUNDATIONAL = "foundational"
    TRUSTED = "trusted"
    CERTIFIED = "certified"


class CheckId(StrEnum):
    """Identifiers for all certification checks.

    Checks are grouped by certification level. Historical IDs without an evaluator
    remain readable in stored results and fail when selected.
    """

    # Foundational checks
    VALID_SKILL_STRUCTURE = "valid_skill_structure"
    BASIC_SECURITY_VALIDATION = "basic_security_validation"
    BASIC_EXECUTION_VALIDATION = "basic_execution_validation"
    CONTENT_QUALITY_REVIEW = "content_quality_review"
    METADATA_COMPLIANCE = "metadata_compliance"

    # Trusted checks
    EVALUATION_ASSETS = "evaluation_assets"
    ADVANCED_SECURITY_VALIDATION = "advanced_security_validation"
    FUNCTIONAL_VALIDATION = "functional_validation"
    INSTRUCTION_QUALITY = "instruction_quality"
    REGISTRY_GOVERNANCE = "registry_governance"
    OPERATIONAL_POLICY_COMPLIANCE = "operational_policy_compliance"
    EFFICIENCY_COST_PROFILING = "efficiency_cost_profiling"
    DATA_PRIVACY_PII_HANDLING = "data_privacy_pii_handling"

    # Certified checks
    ENTERPRISE_STRUCTURE_VALIDATION = "enterprise_structure_validation"
    ENTERPRISE_SECURITY_REVIEW = "enterprise_security_review"
    ENTERPRISE_BEHAVIORAL_TESTING = "enterprise_behavioral_testing"
    ADVANCED_AGENT_VALIDATION = "advanced_agent_validation"
    CONTINUOUS_OPTIMIZATION = "continuous_optimization"
    SAFETY_TOXICITY_BIAS_GUARDRAILS = "safety_toxicity_bias_guardrails"
    RESILIENCE_CHAOS_TESTING = "resilience_chaos_testing"


FOUNDATIONAL_CHECKS = [
    CheckId.VALID_SKILL_STRUCTURE,
    CheckId.BASIC_SECURITY_VALIDATION,
    CheckId.BASIC_EXECUTION_VALIDATION,
    CheckId.CONTENT_QUALITY_REVIEW,
    CheckId.METADATA_COMPLIANCE,
]

TRUSTED_CHECKS = [
    CheckId.EVALUATION_ASSETS,
    CheckId.ADVANCED_SECURITY_VALIDATION,
    CheckId.FUNCTIONAL_VALIDATION,
    CheckId.INSTRUCTION_QUALITY,
    CheckId.OPERATIONAL_POLICY_COMPLIANCE,
]

CERTIFIED_CHECKS = [
    CheckId.ENTERPRISE_STRUCTURE_VALIDATION,
    CheckId.ENTERPRISE_SECURITY_REVIEW,
    CheckId.ENTERPRISE_BEHAVIORAL_TESTING,
    CheckId.ADVANCED_AGENT_VALIDATION,
]


@lru_cache(maxsize=1)
def _load_profiles_yaml(profiles_path: Path | None = None) -> dict[str, Any]:
    return yaml.safe_load((profiles_path or DEFAULT_PROFILES_PATH).read_text())


def get_available_profiles(profiles_path: Path | None = None) -> list[str]:
    return list(_load_profiles_yaml(profiles_path)["profiles"])


def get_default_profile_name(profiles_path: Path | None = None) -> str:
    return _load_profiles_yaml(profiles_path).get("default_profile", "skill")


def load_profile(profile_name: str | None = None, profiles_path: Path | None = None) -> CertificationPolicy:
    """Use the same policy schema for packaged and submission-specific profiles."""
    name = profile_name or get_default_profile_name(profiles_path)
    profiles = _load_profiles_yaml(profiles_path)["profiles"]
    if name not in profiles:
        raise ValueError(f"Unknown certification profile '{name}'. Available: {get_available_profiles(profiles_path)}")
    return CertificationPolicy.model_validate(profiles[name])


def clear_profiles_cache() -> None:
    _load_profiles_yaml.cache_clear()


class CheckResult(BaseModel):
    """Result of a single certification check."""

    check_id: CheckId = Field(description="Unique identifier for the check")
    name: str = Field(description="Human-readable check name")
    passed: bool = Field(description="Whether the check passed")
    score: float = Field(default=1.0, ge=0.0, le=1.0, description="Score from 0-1")
    message: str = Field(default="", description="Details or reason for result")
    source_gate: str | None = Field(
        default=None,
        description="Gate that provided this result (e.g. 'security', 'evaluation')",
    )
    details: dict[str, Any] = Field(
        default_factory=dict,
        description="Additional details from the check",
    )


class LevelResult(BaseModel):
    """Result for a single certification level."""

    level: CertificationLevel = Field(description="The certification level")
    passed: bool = Field(description="Whether all required checks passed")
    checks: list[CheckResult] = Field(
        default_factory=list,
        description="Results of checks required for this level",
    )

    @computed_field
    @property
    def checks_passed(self) -> int:
        """Number of checks that passed."""
        return sum(1 for c in self.checks if c.passed)

    @computed_field
    @property
    def checks_total(self) -> int:
        """Total number of checks for this level."""
        return len(self.checks)

    @computed_field
    @property
    def overall_score(self) -> float:
        """Average score across all checks."""
        if not self.checks:
            return 0.0
        return sum(c.score for c in self.checks) / len(self.checks)


class CertificationResult(BaseModel):
    """Complete certification result across all levels."""

    foundational: LevelResult = Field(description="Foundational level result")
    trusted: LevelResult = Field(description="Trusted level result")
    certified: LevelResult = Field(description="Certified level result")

    @computed_field
    @property
    def highest_level(self) -> CertificationLevel:
        """Highest certification level achieved.

        Levels are hierarchical: Certified requires Trusted, Trusted requires Foundational.
        """
        if self.certified.passed and self.trusted.passed and self.foundational.passed:
            return CertificationLevel.CERTIFIED
        if self.trusted.passed and self.foundational.passed:
            return CertificationLevel.TRUSTED
        if self.foundational.passed:
            return CertificationLevel.FOUNDATIONAL
        return CertificationLevel.NONE

    def get_level_result(self, level: CertificationLevel) -> LevelResult | None:
        """Get the result for a specific level."""
        if level == CertificationLevel.FOUNDATIONAL:
            return self.foundational
        elif level == CertificationLevel.TRUSTED:
            return self.trusted
        elif level == CertificationLevel.CERTIFIED:
            return self.certified
        return None


DEFAULT_THRESHOLDS: dict[CheckId, float] = {
    CheckId.ADVANCED_AGENT_VALIDATION: 0.8,
    CheckId.ADVANCED_SECURITY_VALIDATION: 0.9,
    CheckId.INSTRUCTION_QUALITY: 0.7,
}


def _map_gate_to_checks(gate: GateResult, policy: CertificationPolicy) -> list[CheckResult]:
    """Project one scorecard gate onto the checks it actually measured."""

    def threshold(check_id: CheckId) -> float:
        override = policy.get_threshold(check_id.value)
        return DEFAULT_THRESHOLDS[check_id] if override is None else override

    def check(check_id: CheckId, passed: bool, message: str, *, score: float | None = None, **details) -> CheckResult:
        return CheckResult(
            check_id=check_id,
            name=check_id.value.replace("_", " ").title(),
            passed=passed,
            score=gate.score if score is None else score,
            message=message,
            source_gate=gate.gate_name,
            details={"source_implementation": gate.policy_key or gate.gate_name, **details},
        )

    if gate.gate_type == GateType.ENGINE:
        minimum = threshold(CheckId.ADVANCED_AGENT_VALIDATION)
        high_score = gate.score >= minimum and not gate.details.get("scoring_unavailable")
        return [
            check(CheckId.BASIC_EXECUTION_VALIDATION, gate.passed, gate.message or ""),
            check(CheckId.FUNCTIONAL_VALIDATION, gate.passed, gate.message or ""),
            check(
                CheckId.ADVANCED_AGENT_VALIDATION,
                high_score,
                "High evaluation score indicates advanced validation passed"
                if high_score
                else "Evaluation score unavailable"
                if gate.details.get("scoring_unavailable")
                else f"Score {gate.score:.2f} below {minimum:.2f} threshold for advanced validation",
            ),
        ]
    if gate.gate_type == GateType.SECURITY:
        minimum = threshold(CheckId.ADVANCED_SECURITY_VALIDATION)
        high_score = gate.passed and gate.score >= minimum
        count = len(gate.findings)
        message = "No security findings" if high_score else f"Score {gate.score:.2f} below threshold {minimum}"
        return [
            check(
                CheckId.BASIC_SECURITY_VALIDATION,
                gate.passed,
                gate.message or "",
                findings=[f.model_dump() for f in gate.findings],
            ),
            check(
                CheckId.ADVANCED_SECURITY_VALIDATION,
                high_score,
                "No high/critical findings" if high_score else "Security concerns present",
            ),
            check(
                CheckId.ENTERPRISE_SECURITY_REVIEW,
                high_score and count == 0,
                f"{count} findings require review" if count else message,
                score=max(0.0, 1 - count * 0.1),
            ),
        ]
    if gate.gate_type == GateType.QUALITY:
        passed = gate.score >= threshold(CheckId.INSTRUCTION_QUALITY) and gate.details.get("evidence_complete", True)
        return [
            check(CheckId.CONTENT_QUALITY_REVIEW, gate.passed, gate.message or ""),
            check(
                CheckId.INSTRUCTION_QUALITY,
                passed,
                "Quality review passed" if passed else "Quality evidence missing or below threshold",
            ),
        ]
    return []


def _validate_check_ids(check_ids: list[str]) -> list[CheckId]:
    """Validate and convert string check IDs to CheckId enums.

    Args:
        check_ids: List of check ID strings

    Returns:
        List of validated CheckId enums

    Raises:
        ValueError: If any check ID is not a valid CheckId
    """
    valid_ids = {c.value for c in CheckId}
    result = []
    for check_id in check_ids:
        if check_id not in valid_ids:
            raise ValueError(f"Invalid check ID '{check_id}'. Valid IDs are: {sorted(valid_ids)}")
        result.append(CheckId(check_id))
    return result


def compute_certification(
    gates: list[GateResult],
    validation_passed: bool = True,
    metadata_valid: bool = True,
    has_eval_assets: bool = True,
    policy: CertificationPolicy | None = None,
    operational_policy_result: CheckResult | None = None,
    skill_structure_result: CheckResult | None = None,
) -> CertificationResult:
    """Compute hierarchical certification using only the supplied workflow evidence."""
    policy = policy or CertificationPolicy()
    all_checks: dict[CheckId, CheckResult] = {}

    if skill_structure_result is not None and skill_structure_result.check_id != CheckId.VALID_SKILL_STRUCTURE:
        raise ValueError("skill_structure_result must be a valid_skill_structure check")
    all_checks[CheckId.VALID_SKILL_STRUCTURE] = skill_structure_result or CheckResult(
        check_id=CheckId.VALID_SKILL_STRUCTURE,
        name="Valid Skill Structure",
        passed=False,
        score=0.0,
        message="Skill structure validation result unavailable",
    )

    all_checks[CheckId.METADATA_COMPLIANCE] = CheckResult(
        check_id=CheckId.METADATA_COMPLIANCE,
        name="Metadata Compliance",
        passed=metadata_valid,
        score=1.0 if metadata_valid else 0.0,
        message="Metadata schema valid" if metadata_valid else "Metadata schema invalid",
    )

    all_checks[CheckId.EVALUATION_ASSETS] = CheckResult(
        check_id=CheckId.EVALUATION_ASSETS,
        name="Evaluation Assets",
        passed=has_eval_assets,
        score=1.0 if has_eval_assets else 0.0,
        message="Evaluation assets present" if has_eval_assets else "Missing evaluation assets",
    )

    for gate in gates:
        for check in _map_gate_to_checks(gate, policy):
            if check.check_id not in all_checks:
                all_checks[check.check_id] = check
            elif not check.passed and all_checks[check.check_id].passed:
                # New check fails while existing passes - keep the failing one
                # (conservative: any failure from any source should block certification)
                all_checks[check.check_id] = check

    all_checks.setdefault(
        CheckId.ENTERPRISE_STRUCTURE_VALIDATION,
        CheckResult(
            check_id=CheckId.ENTERPRISE_STRUCTURE_VALIDATION,
            name="Enterprise Structure Validation",
            passed=validation_passed,
            score=1.0 if validation_passed else 0.0,
            message="Derived from AEH submission validation",
        ),
    )

    if operational_policy_result is not None:
        all_checks[CheckId.OPERATIONAL_POLICY_COMPLIANCE] = operational_policy_result
    else:
        all_checks.setdefault(
            CheckId.OPERATIONAL_POLICY_COMPLIANCE,
            CheckResult(
                check_id=CheckId.OPERATIONAL_POLICY_COMPLIANCE,
                name="Operational Policy Compliance",
                passed=False,
                score=0.0,
                message="No operational policy result provided",
            ),
        )

    # A paired pass-rate delta cannot establish historical behavioral stability.
    all_checks[CheckId.ENTERPRISE_BEHAVIORAL_TESTING] = CheckResult(
        check_id=CheckId.ENTERPRISE_BEHAVIORAL_TESTING,
        name="Enterprise Behavioral Testing",
        passed=False,
        score=0.0,
        message="No behavioral testing data provided",
    )

    levels = {}
    prerequisites_passed = True
    for level, defaults in (
        (CertificationLevel.FOUNDATIONAL, FOUNDATIONAL_CHECKS),
        (CertificationLevel.TRUSTED, TRUSTED_CHECKS),
        (CertificationLevel.CERTIFIED, CERTIFIED_CHECKS),
    ):
        custom = policy.get_checks_for_level(level.value)
        ids = _validate_check_ids(custom) if custom is not None else defaults
        checks = [
            all_checks.get(cid)
            or CheckResult(
                check_id=cid,
                name=cid.value.replace("_", " ").title(),
                passed=False,
                score=0.0,
                message="Check not evaluated",
            )
            for cid in ids
        ]
        if not checks:
            logger.warning("Certification level '%s' has no checks configured; level will not pass", level.value)
        prerequisites_passed = prerequisites_passed and bool(checks) and all(c.passed for c in checks)
        levels[level.value] = LevelResult(level=level, passed=prerequisites_passed, checks=checks)
    return CertificationResult(**levels)
