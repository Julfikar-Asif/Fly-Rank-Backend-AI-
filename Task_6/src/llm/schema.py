"""Pydantic contracts for the support triage workflow."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


Category = Literal["billing", "bug", "feature", "other"]
Urgency = Literal["low", "normal", "high"]
Team = Literal["billing", "engineering", "product", "support", "other"]


class TriageRequest(BaseModel):
    """The only accepted input fields for one triage request."""

    model_config = ConfigDict(extra="forbid")

    text: str = Field(min_length=1, max_length=2000)

    @field_validator("text")
    @classmethod
    def text_must_not_be_blank(cls, value: str) -> str:
        # Normalize leading/trailing whitespace before checking and use by the model.
        value = value.strip()
        if not value:
            raise ValueError("text must not be blank")
        return value


class TriageResult(BaseModel):
    """Closed JSON output; every field is validated before it reaches the route."""

    model_config = ConfigDict(extra="forbid")

    category: Category
    urgency: Urgency
    suggested_team: Team
    confidence: float = Field(ge=0.0, le=1.0)
    reason: str = Field(min_length=1, max_length=240)


class TriageRefusal(BaseModel):
    """Explicit, safe response when the provider declines a request."""

    status: Literal["refused"] = "refused"
    reason: str = "The model declined to process this request."
