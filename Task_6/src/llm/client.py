"""Ollama-compatible provider client with timeout, bounded retries, and repair."""

import hashlib
import json
import logging
import os
import random
import re
import time
from collections import OrderedDict
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from threading import Lock
from typing import Protocol

from openai import APIConnectionError, APIStatusError, APITimeoutError, OpenAI
from pydantic import ValidationError

from .schema import TriageRefusal, TriageResult


PROMPT_PATH = Path(__file__).resolve().parents[2] / "prompts" / "triage-v2.md"
QUARANTINE_PATH = Path(__file__).resolve().parents[2] / "logs" / "quarantine.jsonl"
logger = logging.getLogger(__name__)
CACHE_POLICY_VERSION = "1"
_RESULT_CACHE: OrderedDict[str, TriageResult] = OrderedDict()
_RESULT_CACHE_LOCK = Lock()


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
        self.record_usage(started_at, usage, response is not None)

    def record_usage(
        self,
        started_at: float,
        usage: object | None,
        response_received: bool,
    ) -> None:
        self.calls.append(
            {
                "input_tokens": getattr(usage, "prompt_tokens", 0) or 0,
                "output_tokens": getattr(usage, "completion_tokens", 0) or 0,
                "duration_ms": round((time.perf_counter() - started_at) * 1000, 2),
                "response_received": response_received,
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


@dataclass(frozen=True)
class ModelAnswer:
    """Keep refusal metadata separate from model-generated response text."""

    content: str
    refused: bool = False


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


def provider_response_format() -> dict[str, object]:
    """Choose ordinary JSON mode or provider-side JSON Schema enforcement."""
    mode = os.getenv("LLM_RESPONSE_FORMAT", "json_object").strip().lower()
    if mode == "json_object":
        return {"type": "json_object"}
    if mode == "json_schema":
        return {
            "type": "json_schema",
            "json_schema": {
                "name": "triage_result",
                "strict": True,
                "schema": TriageResult.model_json_schema(),
            },
        }
    raise ValueError("LLM_RESPONSE_FORMAT must be 'json_object' or 'json_schema'.")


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


def _cache_size() -> int:
    """Read the bounded in-memory cache size; zero disables caching."""
    size = int(os.getenv("LLM_CACHE_MAX_SIZE", "128"))
    if size < 0:
        raise ValueError("LLM_CACHE_MAX_SIZE cannot be negative.")
    return size


def _cache_key(text: str, prompt: str) -> str:
    """Hash request and behavior-affecting settings without retaining raw input."""
    identity = {
        "text": text,
        "prompt_version": PROMPT_PATH.stem,
        "prompt_sha256": hashlib.sha256(prompt.encode("utf-8")).hexdigest(),
        "model": os.getenv("LLM_MODEL", "gemma3:1b"),
        "base_url": os.getenv("LLM_BASE_URL", "http://localhost:11434/v1"),
        "temperature": os.getenv("LLM_TEMPERATURE", "0"),
        "response_format": os.getenv("LLM_RESPONSE_FORMAT", "json_object"),
        "policy_version": CACHE_POLICY_VERSION,
    }
    encoded = json.dumps(identity, sort_keys=True, ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _cached_result(key: str) -> TriageResult | None:
    if _cache_size() == 0:
        return None
    with _RESULT_CACHE_LOCK:
        result = _RESULT_CACHE.get(key)
        if result is None:
            return None
        _RESULT_CACHE.move_to_end(key)
        return result.model_copy(deep=True)


def _remember_result(key: str, result: TriageResult) -> None:
    size = _cache_size()
    if size == 0:
        return
    with _RESULT_CACHE_LOCK:
        _RESULT_CACHE[key] = result.model_copy(deep=True)
        _RESULT_CACHE.move_to_end(key)
        while len(_RESULT_CACHE) > size:
            _RESULT_CACHE.popitem(last=False)


def clear_result_cache() -> None:
    """Clear cached classifications, primarily for controlled evaluation runs."""
    with _RESULT_CACHE_LOCK:
        _RESULT_CACHE.clear()


def call_model_once(
    client: OpenAI,
    messages: list[dict[str, str]],
    metrics: CallMetrics,
) -> ModelAnswer:
    """Send one provider request and return its text content."""
    model = os.getenv("LLM_MODEL", "gemma3:1b")
    temperature = float(os.getenv("LLM_TEMPERATURE", "0"))
    started_at = time.perf_counter()
    try:
        response = client.chat.completions.create(
            model=model,
            messages=messages,
            temperature=temperature,
            response_format=provider_response_format(),
        )
    except Exception:
        # Failed provider attempts still count as calls and must appear in usage logs.
        metrics.record(started_at, None)
        raise
    metrics.record(started_at, response)
    choice = response.choices[0]
    message = choice.message
    refusal = getattr(message, "refusal", None)
    filtered = getattr(choice, "finish_reason", None) == "content_filter"
    return ModelAnswer(
        content=getattr(message, "content", None) or "",
        refused=bool(refusal) or filtered,
    )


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
) -> ModelAnswer:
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


def _create_stream_with_retry(
    client: OpenAI,
    messages: list[dict[str, str]],
    metrics: CallMetrics,
) -> tuple[Iterable[object], float]:
    """Retry stream setup failures before any response tokens have been sent."""
    model = os.getenv("LLM_MODEL", "gemma3:1b")
    temperature = float(os.getenv("LLM_TEMPERATURE", "0"))
    retries = max(0, int(os.getenv("LLM_MAX_RETRIES", "3")))

    for attempt in range(retries + 1):
        started_at = time.perf_counter()
        try:
            stream = client.chat.completions.create(
                model=model,
                messages=messages,
                temperature=temperature,
                response_format=provider_response_format(),
                stream=True,
            )
            return stream, started_at
        except APITimeoutError as error:
            metrics.record(started_at, None)
            if attempt == retries:
                raise LLMTimeoutError(
                    f"LLM provider timed out after {attempt + 1} attempt(s)."
                ) from error
            time.sleep(retry_delay(error, attempt))
        except APIStatusError as error:
            metrics.record(started_at, None)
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
            time.sleep(retry_delay(error, attempt))
        except APIConnectionError as error:
            metrics.record(started_at, None)
            raise LLMProviderError("Could not connect to the LLM provider.") from error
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


def _validate_or_repair(
    text: str,
    answer: ModelAnswer,
    client: OpenAI,
    prompt: str,
    metrics: CallMetrics,
) -> TriageResult | TriageRefusal:
    if answer.refused:
        return TriageRefusal()

    try:
        return apply_triage_policy(text, validate_result(answer.content))
    except (ValidationError, ValueError, json.JSONDecodeError) as first_error:
        repair_messages = [
            {"role": "system", "content": prompt},
            {"role": "user", "content": encode_user_message(text)},
            {"role": "assistant", "content": answer.content},
            {
                "role": "user",
                "content": (
                    "Your previous answer was rejected for this reason: "
                    f"{first_error}. Return only corrected JSON matching the schema."
                ),
            },
        ]
        metrics.repair_used = True
        try:
            repaired = call_model_with_retry(client, repair_messages, metrics)
        except (LLMTimeoutError, LLMProviderError) as error:
            quarantine_output(
                text=text,
                raw_output=answer.content,
                repair_output=None,
                error=f"Repair call failed: {error}",
            )
            raise
        if repaired.refused:
            return TriageRefusal()
        try:
            return apply_triage_policy(text, validate_result(repaired.content))
        except (ValidationError, ValueError, json.JSONDecodeError) as repair_error:
            quarantine_output(
                text=text,
                raw_output=answer.content,
                repair_output=repaired.content,
                error=(
                    f"Initial validation error: {first_error}; "
                    f"repair validation error: {repair_error}"
                ),
            )
            raise ModelOutputQuarantinedError(
                "model answer remained invalid after one repair and was quarantined"
            ) from repair_error


def triage_with_llm(text: str) -> TriageResult | TriageRefusal:
    """Use a bounded cache, then validate, repair once, or return an explicit refusal."""
    if not is_llm_enabled() or is_stub_enabled():
        return stub_result(text)

    prompt = load_prompt()
    key = _cache_key(text, prompt)
    cached = _cached_result(key)
    if cached is not None:
        return cached

    metrics = CallMetrics()
    try:
        client = create_client()
        messages = [
            {"role": "system", "content": prompt},
            # Separate roles and JSON encoding keep message text from blending into instructions.
            {"role": "user", "content": encode_user_message(text)},
        ]
        answer = call_model_with_retry(client, messages, metrics)
        result = _validate_or_repair(text, answer, client, prompt, metrics)
        if isinstance(result, TriageResult):
            _remember_result(key, result)
        return result
    finally:
        metrics.write_logs()


def stream_triage_events(text: str) -> Iterator[tuple[str, dict[str, object]]]:
    """Yield unvalidated draft deltas, then one authoritative validated result event."""
    if not is_llm_enabled() or is_stub_enabled():
        yield ("complete", stub_result(text).model_dump(mode="json"))
        return

    prompt = load_prompt()
    key = _cache_key(text, prompt)
    cached = _cached_result(key)
    if cached is not None:
        yield ("complete", cached.model_dump(mode="json"))
        return

    metrics = CallMetrics()
    try:
        client = create_client()
        messages = [
            {"role": "system", "content": prompt},
            {"role": "user", "content": encode_user_message(text)},
        ]
        stream, started_at = _create_stream_with_retry(client, messages, metrics)
        content_parts: list[str] = []
        refusal = False
        usage = None
        try:
            for chunk in stream:
                usage = getattr(chunk, "usage", None) or usage
                for choice in getattr(chunk, "choices", []):
                    delta = getattr(choice, "delta", None)
                    refusal_delta = bool(getattr(delta, "refusal", None))
                    refusal = refusal or refusal_delta
                    refusal = refusal or (
                        getattr(choice, "finish_reason", None) == "content_filter"
                    )
                    content = getattr(delta, "content", None)
                    if content and not refusal:
                        content_parts.append(content)
                        yield ("delta", {"text": content})
        except APITimeoutError as error:
            metrics.record_usage(started_at, usage, response_received=True)
            raise LLMTimeoutError("LLM provider timed out while streaming.") from error
        except APIStatusError as error:
            metrics.record_usage(started_at, usage, response_received=True)
            raise LLMProviderError(
                f"LLM provider returned HTTP {error.status_code} while streaming."
            ) from error
        except APIConnectionError as error:
            metrics.record_usage(started_at, usage, response_received=True)
            raise LLMProviderError("LLM provider connection ended while streaming.") from error

        metrics.record_usage(started_at, usage, response_received=True)
        answer = ModelAnswer("".join(content_parts), refused=refusal)
        result = _validate_or_repair(text, answer, client, prompt, metrics)
        if isinstance(result, TriageRefusal):
            yield ("refused", result.model_dump(mode="json"))
            return
        _remember_result(key, result)
        yield ("complete", result.model_dump(mode="json"))
    finally:
        metrics.write_logs()
