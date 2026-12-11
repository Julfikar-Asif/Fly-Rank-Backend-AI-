"""Triage route implementation."""

from fastapi import HTTPException, status

from src.llm.client import LLMError, triage_with_llm
from src.llm.schema import TriageRequest, TriageResult


def triage_message(request: TriageRequest) -> TriageResult:
    """Convert provider failures into a clear upstream error instead of raw model text."""
    try:
        return triage_with_llm(request.text)
    except LLMError as error:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="The model could not produce a valid triage answer.",
        ) from error
