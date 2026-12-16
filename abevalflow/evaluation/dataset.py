"""Load flat GitHub cases and ordered conversation cases from the same JSON format."""

import hashlib
import json
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from .http import EvaluationError


class Expectations(BaseModel):
    model_config = ConfigDict(extra="allow")

    expected_response: str | list[str] | None = None
    expected_behavior: list[str] = Field(default_factory=list)
    expected_tools: list[str] | None = None


class Turn(Expectations):
    question: str = Field(min_length=1)
    question_type: str = "free_form"
    options: list[str] | None = None


class Dimension(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(pattern=r"^[a-z][a-z0-9_]{0,63}$")
    weight: float = Field(gt=0, le=1)
    rubric: str = Field(min_length=1)


class ConversationExpectations(Expectations):
    dimensions: list[Dimension] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_dimensions(self):
        names = {dimension.name for dimension in self.dimensions}
        if "overall_score" in names or len(names) != len(self.dimensions):
            raise ValueError("Dimension names must be unique and cannot use overall_score")
        if self.dimensions and abs(sum(d.weight for d in self.dimensions) - 1) > 1e-9:
            raise ValueError("Dimension weights must total 1")
        return self


class Case(Turn):
    id: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,99}$")
    question: str | None = Field(default=None, min_length=1)
    turns: list[Turn] = Field(default_factory=list)
    conversation_expectations: ConversationExpectations | None = None

    @model_validator(mode="after")
    def validate_shape(self):
        if (self.question is None) == (not self.turns):
            raise ValueError("Supply exactly one of question or nonempty turns")
        if self.question is not None and self.conversation_expectations is not None:
            raise ValueError("conversation_expectations requires turns")
        return self

    @property
    def ordered_turns(self) -> list[Turn]:
        return self.turns if self.question is None else [Turn.model_validate(self.model_dump())]


def load_dataset(path: Path, case_id: str | None) -> tuple[list[Case], str]:
    try:
        content = path.read_bytes()
        rows = json.loads(content)
    except (OSError, ValueError, RecursionError):
        raise EvaluationError("Could not read the dataset as JSON") from None
    if not isinstance(rows, list) or not rows:
        raise EvaluationError("Dataset must be a nonempty JSON array")
    cases = []
    seen = set()
    for index, row in enumerate(rows, 1):
        try:
            case = Case.model_validate(row)
        except ValidationError as error:
            field = ".".join(map(str, error.errors(include_input=False)[0]["loc"]))
            raise EvaluationError(
                f"Invalid dataset case at row {index}" + (f", field {field}" if field else "")
            ) from None
        if case.id in seen:
            raise EvaluationError(f"Duplicate case ID at dataset row {index}")
        seen.add(case.id)
        if case_id is None or case.id == case_id:
            cases.append(case)
    if not cases:
        raise EvaluationError("The selected case ID was not found in the dataset")
    return cases, hashlib.sha256(content).hexdigest()
