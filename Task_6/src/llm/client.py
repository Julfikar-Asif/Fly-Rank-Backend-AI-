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


class LLMError(RuntimeError):
    """Raised when an LLM provider cannot produce a valid answer."""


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
    """Accept one JSON object, including an optional Markdown code fence."""
    text = raw.strip()
    fenced = re.fullmatch(r"```(?:json)?\s*(.*?)\s*```", text, flags=re.DOTALL | re.IGNORECASE)
    if fenced:
        text = fenced.group(1).strip()

    try:
        value = json.loads(text)
    except json.JSONDecodeError as error:
        raise ValueError(f"invalid JSON: {error}") from error
    if not isinstance(value, dict):
        raise ValueError("model answer must be a JSON object")
    return value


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
    if not content:
        raise LLMError("model returned an empty answer")
    return content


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
                    "Your previous answer did not satisfy the required JSON schema. "
                    f"Validation error: {first_error}. Return only a corrected JSON object."
                ),
            },
        ]
        # The repair is deliberately a separate, one-time call after the first parse fails.
        try:
            repaired = call_model_once(client, repair_messages)
        except Exception as error:
            raise LLMError(f"model repair call failed: {error}") from error
        try:
            return validate_result(repaired)
        except (ValidationError, ValueError, json.JSONDecodeError) as repair_error:
            raise LLMError(f"model answer failed validation after repair: {repair_error}") from repair_error
