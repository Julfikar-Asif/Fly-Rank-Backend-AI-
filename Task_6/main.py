"""FastAPI entry point for the Task 6 support-message triage service."""

import logging
import os
from pathlib import Path

import uvicorn
from dotenv import load_dotenv
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from src.llm.client import is_stub_enabled
from src.llm.schema import TriageRequest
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


@app.post("/triage", summary="Classify a support message")
def triage(request: TriageRequest) -> dict[str, object]:
    """Validate input, call the LLM workflow, and return only the closed output shape."""
    return triage_message(request).model_dump(mode="json")


if __name__ == "__main__":
    uvicorn.run(
        "main:app",
        host="127.0.0.1",
        port=int(os.getenv("PORT", "8000")),
        reload=True,
    )
