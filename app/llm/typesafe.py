"""Typed System One requests and responses for TypeSafe Jev."""

import json
from datetime import datetime
from email.utils import parsedate_to_datetime
from math import isfinite
from typing import Annotated, Literal

from pydantic import Field, JsonValue

from app.contracts.common import FrozenModel

SYSTEM_ONE_URL = "https://api.typesafe.ai/v1/systemone"

type Content = str | dict[str, JsonValue] | list[JsonValue]
Probability = Annotated[float, Field(ge=0, le=1, strict=True, allow_inf_nan=False)]


class NoulQuestion(FrozenModel):
    """Ask whether a statement is true in the supplied state."""

    type: Literal["noul"]
    instructions: Content
    criteria: dict[Literal["true", "false"], Content] | None = None


class ChoiceQuestion(FrozenModel):
    """Select exactly one of the named options."""

    type: Literal["choice"]
    instructions: Content
    criteria: dict[str, Content | None] = Field(min_length=1, max_length=255)


class NoulAnswer(FrozenModel):
    """Probability that the statement is true."""

    type: Literal["noul"]
    noul: Probability


class ChoiceAnswer(FrozenModel):
    """Selected option and distribution over the supplied option names."""

    type: Literal["choice"]
    choice: str
    confidence: Probability
    probabilities: dict[str, Probability]


Question = Annotated[NoulQuestion | ChoiceQuestion, Field(discriminator="type")]
Answer = Annotated[NoulAnswer | ChoiceAnswer, Field(discriminator="type")]


class SystemOneRequest(FrozenModel):
    """Validated request in the order that is sent to the model."""

    model: str = Field(min_length=1)
    state: str | dict[str, JsonValue]
    questions: dict[str, Question] = Field(min_length=1)

    def serialize(self) -> str:
        """Stable JSON that preserves option order, which can influence a Choice."""
        return json.dumps(
            self.model_dump(mode="json", exclude_none=True),
            ensure_ascii=False,
            separators=(",", ":"),
            allow_nan=False,
        )


class SystemOneUsage(FrozenModel):
    """The token counts in the accepted API response."""

    input_tokens: int = Field(ge=0, strict=True)
    output_tokens: int = Field(ge=0, strict=True)


class SystemOneResponse(FrozenModel):
    """Validated typed decisions and token counts from one request."""

    model: str
    answers: dict[str, Answer]
    usage: SystemOneUsage

    def matches(self, request: SystemOneRequest) -> bool:
        """Check model, question IDs, answer kinds and allowed option IDs."""
        if self.model != request.model or self.answers.keys() != request.questions.keys():
            return False
        for key, question in request.questions.items():
            answer = self.answers[key]
            if isinstance(question, ChoiceQuestion):
                if (
                    not isinstance(answer, ChoiceAnswer)
                    or answer.choice not in question.criteria
                    or answer.probabilities.keys() != question.criteria.keys()
                ):
                    return False
            elif not isinstance(answer, NoulAnswer):
                return False
        return True


class TypeSafeHTTPError(Exception):
    """An HTTP failure stripped of provider bodies and request headers."""

    def __init__(self, code: int) -> None:
        super().__init__(f"TypeSafe HTTP {code}")
        self.code = code


def retry_after_seconds(value: str, now: datetime) -> float | None:
    """Read Retry-After seconds or HTTP date, ignoring malformed values."""
    try:
        delay = float(value)
    except ValueError:
        try:
            at = parsedate_to_datetime(value)
            delay = (at - now).total_seconds()
        except (TypeError, ValueError, OverflowError):
            return None
    return max(delay, 0) if isfinite(delay) else None
