"""Triage route implementation."""

from http import HTTPStatus

from fastapi import HTTPException, status

from src.llm.client import (
    LLMError,
    LLMProviderError,
    LLMTimeoutError,
    ModelOutputQuarantinedError,
    QuarantineWriteError,
    triage_with_llm,
)
from src.llm.schema import TriageRequest, TriageResult


def triage_message(request: TriageRequest) -> TriageResult:
    """Convert provider failures into a clear upstream error instead of raw model text."""
    try:
        return triage_with_llm(request.text)
    except QuarantineWriteError as error:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Could not save the invalid model response to quarantine.",
        ) from error
    except LLMTimeoutError as error:
        raise HTTPException(
            status_code=status.HTTP_504_GATEWAY_TIMEOUT,
            detail=str(error),
        ) from error
    except LLMProviderError as error:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=str(error),
        ) from error
    except ModelOutputQuarantinedError as error:
        raise HTTPException(
            status_code=HTTPStatus.UNPROCESSABLE_ENTITY,
            detail="The model returned invalid output after one repair; it was quarantined.",
        ) from error
    except LLMError as error:
        raise HTTPException(
            status_code=HTTPStatus.UNPROCESSABLE_ENTITY,
            detail="The model could not produce a valid triage answer.",
        ) from error
