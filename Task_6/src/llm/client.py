"""Ollama-compatible provider client with timeout, bounded retries, and repair."""

import json
import logging
import os
import random
import re
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Protocol

from openai import APIConnectionError, APIStatusError, APITimeoutError, OpenAI
from pydantic import ValidationError

from .schema import TriageResult


PROMPT_PATH = Path(__file__).resolve().parents[2] / "prompts" / "triage-v2.md"
QUARANTINE_PATH = Path(__file__).resolve().parents[2] / "logs" / "quarantine.jsonl"
logger = logging.getLogger(__name__)


class LLMError(RuntimeError):
    """Raised when an LLM provider cannot produce a valid answer."""


class LLMTimeoutError(LLMError):
    """Raised when the provider keeps timing out after the configured retries."""


class LLMProviderError(LLMError):
    """Raised for provider errors that cannot be fixed by retrying."""


class ModelOutputQuarantinedError(LLMError):
    """Raised when invalid model output remains invalid after one repair."""


class QuarantineWriteError(RuntimeError):
    """Raised when a failed model response cannot be written to quarantine."""


@dataclass
class CallMetrics:
    """Collect one structured usage record for every request sent to the provider."""

    calls: list[dict[str, object]] = field(default_factory=list)
    repair_used: bool = False

    def record(self, started_at: float, response: object | None) -> None:
        usage = getattr(response, "usage", None)
        self.calls.append(
            {
                "input_tokens": getattr(usage, "prompt_tokens", 0) or 0,
                "output_tokens": getattr(usage, "completion_tokens", 0) or 0,
                "duration_ms": round((time.perf_counter() - started_at) * 1000, 2),
                "response_received": response is not None,
            }
        )

    def write_logs(self) -> None:
        """Emit JSON logs after the repair outcome is known."""
        for call in self.calls:
            logger.info(
                "%s",
                json.dumps(
                    {
                        "event": "llm_call",
                        "prompt_version": PROMPT_PATH.stem,
                        "model": os.getenv("LLM_MODEL", "gemma3:1b"),
                        **call,
                        "repair_used": self.repair_used,
                    }
                ),
            )


def is_stub_enabled() -> bool:
    """Prefer the explicit stage-one flag, while honoring the earlier LLM_MODE setting."""
    stub_setting = os.getenv("LLM_STUB")
    if stub_setting is not None:
        return stub_setting.strip() == "1"
    return os.getenv("LLM_MODE", "stub").strip().lower() == "stub"


def is_llm_enabled() -> bool:
    """Allow operators to bypass the provider without changing code or restarting."""
    return os.getenv("LLM_ENABLED", "true").strip().lower() != "false"


class CompletionClient(Protocol):
    """Small protocol that makes provider replacement and tests straightforward."""

    chat: object


def create_client() -> OpenAI:
    """Create an OpenAI-compatible client configured for Ollama or an alternate lane."""
    base_url = os.getenv("LLM_BASE_URL", "http://localhost:11434/v1")
    api_key = os.getenv("LLM_API_KEY", "ollama")
    timeout = float(os.getenv("LLM_TIMEOUT_SECONDS", "30"))
    # Disable the SDK's hidden retries so only our documented policy controls calls.
    return OpenAI(
        base_url=base_url,
        api_key=api_key,
        timeout=timeout,
        max_retries=0,
    )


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


def apply_triage_policy(text: str, result: TriageResult) -> TriageResult:
    """Keep urgency and uncertainty rules deterministic after validating model output."""
    lowered = text.lower()
    explicit_high_urgency = any(
        phrase in lowered
        for phrase in (
            "urgent",
            "emergency",
            "security breach",
            "hacked",
            "outage",
            "service is down",
            "all users are down",
        )
    )
    if explicit_high_urgency:
        urgency = "high"
    elif result.category in {"billing", "bug"}:
        urgency = "normal"
    else:
        urgency = "low"

    uncertainty_markers = (
        "not sure",
        "don't know",
        "do not know",
        "can't explain",
        "cannot explain",
        "stopped working",
        "something seems wrong",
        "something about my account seems wrong",
    )
    is_underspecified = len(lowered.split()) <= 3 or any(
        marker in lowered for marker in uncertainty_markers
    )
    confidence = result.confidence
    if result.category == "other" and is_underspecified:
        confidence = min(confidence, 0.49)

    # These are deterministic product rules, not model judgments; keep them stable in the API.
    return TriageResult.model_validate(
        {
            **result.model_dump(),
            "urgency": urgency,
            "confidence": confidence,
        }
    )


def stub_result(text: str) -> TriageResult:
    """Return one fixed valid object without making a provider request."""
    return TriageResult(
        category="other",
        urgency="low",
        suggested_team="support",
        confidence=0.1,
        reason="Stub response; no model call was made.",
    )


def call_model_once(
    client: OpenAI,
    messages: list[dict[str, str]],
    metrics: CallMetrics,
) -> str:
    """Send one provider request and return its text content."""
    model = os.getenv("LLM_MODEL", "gemma3:1b")
    temperature = float(os.getenv("LLM_TEMPERATURE", "0"))
    started_at = time.perf_counter()
    try:
        response = client.chat.completions.create(
            model=model,
            messages=messages,
            temperature=temperature,
            response_format={"type": "json_object"},
        )
    except Exception:
        # Failed provider attempts still count as calls and must appear in usage logs.
        metrics.record(started_at, None)
        raise
    metrics.record(started_at, response)
    content = response.choices[0].message.content
    return content or ""


def is_retriable(error: Exception) -> bool:
    """Only timeouts, rate limits, and provider server errors are retried."""
    if isinstance(error, APITimeoutError):
        return True
    if isinstance(error, APIStatusError):
        return error.status_code in {408, 429} or error.status_code >= 500
    return False


def retry_after_seconds(error: APIStatusError) -> float | None:
    """Read Retry-After as seconds or an HTTP date when a provider sends it."""
    value = error.response.headers.get("retry-after")
    if not value:
        return None
    try:
        return max(0.0, float(value))
    except ValueError:
        try:
            retry_at = parsedate_to_datetime(value)
        except (TypeError, ValueError, OverflowError):
            return None
        if retry_at.tzinfo is None:
            retry_at = retry_at.replace(tzinfo=timezone.utc)
        return max(0.0, (retry_at - datetime.now(timezone.utc)).total_seconds())


def retry_delay(error: Exception, retry_index: int) -> float:
    """Prefer a 429 Retry-After value; otherwise use exponential backoff plus jitter."""
    if isinstance(error, APIStatusError) and error.status_code == 429:
        provider_delay = retry_after_seconds(error)
        if provider_delay is not None:
            return provider_delay
    return (2**retry_index) + random.uniform(0.0, 0.25)


def call_model_with_retry(
    client: OpenAI,
    messages: list[dict[str, str]],
    metrics: CallMetrics,
) -> str:
    """Apply our retry policy; the SDK itself is configured not to retry."""
    retries = max(0, int(os.getenv("LLM_MAX_RETRIES", "3")))
    for attempt in range(retries + 1):
        retry_error: Exception | None = None
        try:
            return call_model_once(client, messages, metrics)
        except APITimeoutError as error:
            if attempt == retries:
                raise LLMTimeoutError(
                    f"LLM provider timed out after {attempt + 1} attempt(s)."
                ) from error
            retry_error = error
        except APIStatusError as error:
            if not is_retriable(error):
                raise LLMProviderError(
                    f"LLM provider rejected the request (HTTP {error.status_code})."
                ) from error
            if attempt == retries:
                if error.status_code == 408:
                    raise LLMTimeoutError(
                        f"LLM provider timed out after {attempt + 1} attempt(s)."
                    ) from error
                raise LLMProviderError(
                    f"LLM provider returned HTTP {error.status_code} after "
                    f"{attempt + 1} attempt(s)."
                ) from error
            retry_error = error
        except APIConnectionError as error:
            raise LLMProviderError("Could not connect to the LLM provider.") from error

        if retry_error is None:
            raise LLMProviderError("LLM provider request failed.")
        time.sleep(retry_delay(retry_error, attempt))
    raise LLMProviderError("LLM provider request failed.")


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
    if not is_llm_enabled() or is_stub_enabled():
        return stub_result(text)

    metrics = CallMetrics()
    try:
        client = create_client()
        prompt = load_prompt()
        messages = [
            {"role": "system", "content": prompt},
            # Separate roles and JSON encoding keep message text from blending into instructions.
            {"role": "user", "content": encode_user_message(text)},
        ]
        raw = call_model_with_retry(client, messages, metrics)

        try:
            return apply_triage_policy(text, validate_result(raw))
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
            # The repair is deliberately a separate, one-time call after validation fails.
            metrics.repair_used = True
            try:
                repaired = call_model_with_retry(client, repair_messages, metrics)
            except (LLMTimeoutError, LLMProviderError) as error:
                quarantine_output(
                    text=text,
                    raw_output=raw,
                    repair_output=None,
                    error=f"Repair call failed: {error}",
                )
                raise
            try:
                return apply_triage_policy(text, validate_result(repaired))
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
    finally:
        metrics.write_logs()
