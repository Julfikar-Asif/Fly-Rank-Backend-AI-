"""Ollama-compatible provider client with timeout, bounded retries, and repair."""

import json
import os
import re
import time
from pathlib import Path
from typing import Protocol

from openai import APIConnectionError, APIStatusError, APITimeoutError, OpenAI
from pydantic import ValidationError

from .schema import TriageResult


PROMPT_PATH = Path(__file__).resolve().parents[2] / "prompts" / "triage-v1.md"
QUARANTINE_PATH = Path(__file__).resolve().parents[2] / "logs" / "quarantine.jsonl"


class LLMError(RuntimeError):
    """Raised when an LLM provider cannot produce a valid answer."""


class ModelOutputQuarantinedError(LLMError):
    """Raised when invalid model output remains invalid after one repair."""


class QuarantineWriteError(RuntimeError):
    """Raised when a failed model response cannot be written to quarantine."""


def is_stub_enabled() -> bool:
    """Prefer the explicit stage-one flag, while honoring the earlier LLM_MODE setting."""
    stub_setting = os.getenv("LLM_STUB")
    if stub_setting is not None:
        return stub_setting.strip() == "1"
    return os.getenv("LLM_MODE", "stub").strip().lower() == "stub"


class CompletionClient(Protocol):
    """Small protocol that makes provider replacement and tests straightforward."""

    chat: object


def create_client() -> OpenAI:
    """Create an OpenAI-compatible client configured for Ollama or an alternate lane."""
    base_url = os.getenv("LLM_BASE_URL", "http://localhost:11434/v1")
    api_key = os.getenv("LLM_API_KEY", "ollama")
    timeout = float(os.getenv("LLM_TIMEOUT_SECONDS", "20"))
    return OpenAI(base_url=base_url, api_key=api_key, timeout=timeout)


def load_prompt() -> str:
    """Load the versioned prompt from disk so prompt text is never hard-coded."""
    return PROMPT_PATH.read_text(encoding="utf-8")


def encode_user_message(text: str) -> str:
    """Keep untrusted input in its own role and escape it as a JSON string value."""
    return json.dumps({"text": text}, ensure_ascii=False)


def parse_json_object(raw: str) -> dict[str, object]:
    """Extract one JSON object from plain output, prose, or a Markdown code fence."""
    text = raw.strip()
    fenced = re.search(
        r"```(?:json)?\s*(.*?)\s*```",
        text,
        flags=re.DOTALL | re.IGNORECASE,
    )
    if fenced:
        text = fenced.group(1).strip()

    decoder = json.JSONDecoder()
    if text.startswith(("{", "[")):
        try:
            value, _ = decoder.raw_decode(text)
        except json.JSONDecodeError as error:
            raise ValueError(f"invalid JSON: {error}") from error
        if not isinstance(value, dict):
            raise ValueError("model answer must be a JSON object")
        return value

    # A short preamble is allowed; raw_decode finds the complete object without
    # being confused by braces nested inside strings or objects.
    for index, character in enumerate(text):
        if character != "{":
            continue
        try:
            value, _ = decoder.raw_decode(text, index)
        except json.JSONDecodeError:
            continue
        if isinstance(value, dict):
            return value
    raise ValueError("model answer does not contain a valid JSON object")


def validate_result(raw: str) -> TriageResult:
    """Parse and validate model output against the closed TriageResult contract."""
    return TriageResult.model_validate(parse_json_object(raw))


def stub_result(text: str) -> TriageResult:
    """Return one fixed valid object without making a provider request."""
    return TriageResult(
        category="other",
        urgency="low",
        suggested_team="support",
        confidence=0.1,
        reason="Stub response; no model call was made.",
    )


def call_model_once(client: OpenAI, messages: list[dict[str, str]]) -> str:
    """Send one provider request and return its text content."""
    model = os.getenv("LLM_MODEL", "gemma3:1b")
    temperature = float(os.getenv("LLM_TEMPERATURE", "0"))
    response = client.chat.completions.create(
        model=model,
        messages=messages,
        temperature=temperature,
        response_format={"type": "json_object"},
    )
    content = response.choices[0].message.content
    return content or ""


def is_retriable(error: Exception) -> bool:
    """Retry only provider transport failures and throttling/server statuses."""
    if isinstance(error, (APITimeoutError, APIConnectionError)):
        return True
    if isinstance(error, APIStatusError):
        return error.status_code == 429 or error.status_code >= 500
    return False


def call_model_with_retry(client: OpenAI, prompt: str, text: str) -> str:
    """Bound provider retries to two attempts; validation failures are handled separately."""
    attempts = int(os.getenv("LLM_MAX_RETRIES", "2"))
    if attempts < 1:
        attempts = 1

    messages = [
        {"role": "system", "content": prompt},
        # Separate roles and JSON encoding keep message text from blending into instructions.
        {"role": "user", "content": encode_user_message(text)},
    ]
    last_error: Exception | None = None
    for attempt in range(attempts):
        try:
            return call_model_once(client, messages)
        except Exception as error:
            if not is_retriable(error):
                raise LLMError(f"model provider rejected the request: {error}") from error
            if attempt == attempts - 1:
                raise LLMError(f"model provider unavailable after {attempts} attempts: {error}") from error
            last_error = error
            time.sleep(0.25 * (attempt + 1))
    if last_error is not None:
        raise last_error
    raise LLMError("model call failed")


def quarantine_output(
    *,
    text: str,
    raw_output: str,
    repair_output: str | None,
    error: str,
) -> None:
    """Append rejected model content and its context to the local JSONL quarantine."""
    record = {
        "input": text,
        "raw_output": raw_output,
        "repair_output": repair_output,
        "error": error,
        "prompt_version": PROMPT_PATH.stem,
    }
    try:
        QUARANTINE_PATH.parent.mkdir(parents=True, exist_ok=True)
        with QUARANTINE_PATH.open("a", encoding="utf-8") as quarantine_file:
            quarantine_file.write(json.dumps(record, ensure_ascii=False) + "\n")
    except (OSError, UnicodeError) as write_error:
        raise QuarantineWriteError(
            "Could not write the rejected model output to quarantine."
        ) from write_error


def triage_with_llm(text: str) -> TriageResult:
    """Call Ollama once, repair malformed output once, then validate or quarantine."""
    if is_stub_enabled():
        return stub_result(text)

    client = create_client()
    prompt = load_prompt()
    raw = call_model_with_retry(client, prompt, text)

    try:
        return validate_result(raw)
    except (ValidationError, ValueError, json.JSONDecodeError) as first_error:
        repair_messages = [
            {"role": "system", "content": prompt},
            {"role": "user", "content": encode_user_message(text)},
            {"role": "assistant", "content": raw},
            {
                "role": "user",
                "content": (
                    "Your previous answer was rejected for this reason: "
                    f"{first_error}. Return only corrected JSON matching the schema."
                ),
            },
        ]
        # The repair is deliberately a separate, one-time call after the first parse fails.
        try:
            repaired = call_model_once(client, repair_messages)
        except Exception as error:
            quarantine_output(
                text=text,
                raw_output=raw,
                repair_output=None,
                error=f"Repair call failed: {error}",
            )
            raise ModelOutputQuarantinedError(
                "model repair call failed; the rejected output was quarantined"
            ) from error
        try:
            return validate_result(repaired)
        except (ValidationError, ValueError, json.JSONDecodeError) as repair_error:
            quarantine_output(
                text=text,
                raw_output=raw,
                repair_output=repaired,
                error=(
                    f"Initial validation error: {first_error}; "
                    f"repair validation error: {repair_error}"
                ),
            )
            raise ModelOutputQuarantinedError(
                "model answer remained invalid after one repair and was quarantined"
            ) from repair_error
