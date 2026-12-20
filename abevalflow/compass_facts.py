"""Receipt models for reading scorecards from the retired direct Compass publisher."""

from datetime import UTC, datetime

from pydantic import BaseModel, Field


class FactPushResult(BaseModel):
    """Result of a single fact push attempt."""

    gate_name: str = Field(description="Name of the gate whose fact was pushed")
    fact_ref: str = Field(description="Fact reference that was used")
    success: bool = Field(description="Whether the push succeeded")
    error: str | None = Field(default=None, description="Error message if push failed")
    pushed_at: datetime = Field(
        default_factory=lambda: datetime.now(UTC),
        description="Timestamp of the push attempt",
    )


class CertificationFactPushResult(BaseModel):
    """Result of pushing a certification level, summary, or check fact."""

    level: str = Field(description="Certification level, summary, or standalone check fact name")
    fact_ref: str = Field(description="Fact reference that was used")
    success: bool = Field(description="Whether the push succeeded")
    error: str | None = Field(default=None, description="Error message if push failed")
    pushed_at: datetime = Field(
        default_factory=lambda: datetime.now(UTC),
        description="Timestamp of the push attempt",
    )
