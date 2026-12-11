"""FastAPI entry point for the Task 6 support-message triage service."""

import json
import logging
import os
from collections.abc import Iterator
from pathlib import Path

import uvicorn
from dotenv import load_dotenv
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, StreamingResponse

from src.llm.client import (
    LLMError,
    LLMProviderError,
    LLMTimeoutError,
    ModelOutputQuarantinedError,
    QuarantineWriteError,
    is_stub_enabled,
    stream_triage_events,
)
from src.llm.schema import TriageRefusal, TriageRequest, TriageResult
from src.routes.triage import triage_message


# Load a local .env from the Task_6 directory without overriding shell variables.
load_dotenv(Path(__file__).with_name(".env"))
logging.basicConfig(level=logging.INFO)

app = FastAPI(
    title="Task 6 - Ollama Triage API",
    version="1.0.0",
    description="One structured support-message classification request in, one validated JSON answer out.",
)


@app.exception_handler(RequestValidationError)
async def handle_invalid_request(
    request: Request, error: RequestValidationError
) -> JSONResponse:
    """Return a compact 400 error that identifies every invalid request field."""
    details = []
    for issue in error.errors():
        field = ".".join(
            str(part) for part in issue["loc"] if part not in {"body", "query", "path"}
        )
        details.append(f"{field or 'request'}: {issue['msg']}")
    return JSONResponse(status_code=400, content={"error": "; ".join(details)})


@app.get("/health", summary="Check API setup")
def health() -> dict[str, str]:
    """Report whether the service is configured for Ollama or stub mode."""
    llm_mode = "stub" if is_stub_enabled() else os.getenv("LLM_MODE", "ollama").strip().lower()
    return {"status": "ok", "llm_mode": llm_mode}


@app.post(
    "/triage",
    summary="Classify a support message",
    response_model=TriageResult | TriageRefusal,
)
def triage(request: TriageRequest) -> TriageResult | TriageRefusal:
    """Validate input and return a closed triage result or refusal response."""
    return triage_message(request)


def sse_events(text: str) -> Iterator[str]:
    """Format provider deltas and final outcomes as server-sent events."""
    try:
        for event_name, event_data in stream_triage_events(text):
            yield (
                f"event: {event_name}\n"
                f"data: {json.dumps(event_data, ensure_ascii=False)}\n\n"
            )
    except QuarantineWriteError:
        yield 'event: error\ndata: {"detail":"Could not save invalid model output."}\n\n'
    except LLMTimeoutError as error:
        yield f"event: error\ndata: {json.dumps({'detail': str(error)})}\n\n"
    except LLMProviderError as error:
        yield f"event: error\ndata: {json.dumps({'detail': str(error)})}\n\n"
    except ModelOutputQuarantinedError:
        yield (
            'event: error\ndata: {"detail":"The model returned invalid output '
            'after one repair; it was quarantined."}\n\n'
        )
    except LLMError:
        yield (
            'event: error\ndata: {"detail":"The model could not produce a valid '
            'triage answer."}\n\n'
        )


@app.post(
    "/triage/stream",
    summary="Stream draft tokens and a final validated result",
    response_class=StreamingResponse,
)
def triage_stream(request: TriageRequest) -> StreamingResponse:
    """Stream draft deltas; clients must wait for the final complete event."""
    return StreamingResponse(
        sse_events(request.text),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


if __name__ == "__main__":
    uvicorn.run(
        "main:app",
        host="127.0.0.1",
        port=int(os.getenv("PORT", "8000")),
        reload=True,
    )
