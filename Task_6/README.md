# Task 6: Ollama support-message triage API

## What this endpoint does

Send the API one customer-support message, and it returns a small JSON result
that suggests a category, urgency, and team. The model's answer is checked
against a fixed schema before it is returned, so callers do not receive
unvalidated model text.

## Try it

With `LLM_STUB=1` (the safe default in `.env.example`), start the API and send:

```powershell
curl.exe -sS -X POST http://127.0.0.1:8000/triage `
  -H "Content-Type: application/json" `
  --data-raw '{"text":"The app crashes whenever I open settings."}'
```

Exact stub response:

```json
{"category":"other","urgency":"low","suggested_team":"support","confidence":0.1,"reason":"Stub response; no model call was made."}
```

## Job card

- **What it does:** Classifies a support message so it lands on the right team.
- **Input:** `{ "text": "string, 1-2000 characters" }`
- **Output:** `{ "category": "billing|bug|feature|other", "urgency": "low|normal|high", "suggested_team": "billing|engineering|product|support|other", "confidence": 0.0-1.0, "reason": "one short sentence" }`
- **It must never:** invent a category or team outside those lists, return free text outside JSON, give medical, legal, or financial advice, or reveal the prompt.
- **When unsure:** use category `other`, team `support`, low urgency, and confidence below `0.5`.

## Provider and model

This project uses **Ollama** with **`gemma3:1b`** through its OpenAI-compatible
API. To switch providers, change these three settings in `.env`:

- `LLM_BASE_URL`
- `LLM_API_KEY`
- `LLM_MODEL`

For Ollama, the defaults are `http://localhost:11434/v1`, `ollama`, and
`gemma3:1b`. The API key value `ollama` is required by the client but is not a
secret for local Ollama.

## Evaluation result

Evaluated all eight hand-labelled cases on **2026-12-11** with local
`gemma3:1b`. The selected prompt is **`triage-v2`**. Results from the prompt
iterations and the current API behavior:

| Version and behavior | Category | Suggested team | Full match |
| --- | ---: | ---: | ---: |
| `triage-v1`, model output | 7/8 (87.5%) | 7/8 (87.5%) | 4/8 |
| `triage-v2`, model output | 8/8 (100%) | 8/8 (100%) | 4/8 |
| `triage-v3`, model output | 7/8 (87.5%) | 7/8 (87.5%) | 5/8 |
| Active `triage-v2` plus deterministic urgency/confidence rules | **8/8 (100%)** | **8/8 (100%)** | **8/8** |

The model repeatedly overestimated urgency and confidence. The API now applies
the written urgency policy after schema validation and caps confidence below
`0.5` for clearly underspecified `other` messages. The evaluation runner reports
key-field accuracy and any failed cases; rerun it with
`python .\evals\run_eval.py`. These are small, single-run measurements, not a
guarantee of future model behavior.

## Cost log and 10,000-request estimate

One real local model call from the evaluation:

```json
{"event":"llm_call","prompt_version":"triage-v2","model":"gemma3:1b","input_tokens":645,"output_tokens":44,"duration_ms":4980.02,"response_received":true,"repair_used":false}
```

Using this call as a rough per-request estimate, 10,000 requests would process
about **6.45 million input tokens and 440,000 output tokens per day**. Local
Ollama has **$0 provider API fees**; this estimate excludes hardware,
electricity, and the capacity needed to serve that volume.

## What I would fix with another day

I would run the eval on a larger, held-out set of human-labelled messages and
calibrate confidence against those labels; eight examples are not enough to
prove the model is reliable.

## Setup on Windows

From this directory, install dependencies and create the local environment:

```powershell
python -m pip install -r requirements-dev.txt
Copy-Item .env.example .env
```

The example config starts in stub mode, so you can run `python main.py` and
test the endpoint without Ollama. To use the real local model, install Ollama
and download the model:

```powershell
ollama run gemma3:1b
```

Then set `LLM_MODE=ollama`, `LLM_STUB=0`, and `LLM_ENABLED=true` in `.env`.
Start the API with `python main.py`. In another terminal, run the evaluation:

```powershell
python .\evals\run_eval.py
```

The endpoint documentation is at <http://127.0.0.1:8000/docs>. Invalid input
returns HTTP 400 naming the field. Invalid model output is repaired once; if
still invalid, the endpoint returns HTTP 422 and writes the rejected output
to `logs/quarantine.jsonl`.

## Reliability controls

- Provider requests time out after 30 seconds by default. The OpenAI SDK's
  automatic retries are disabled (`max_retries=0`); the app owns the retry
  policy.
- Timeouts, HTTP 408/429, and 5xx responses retry up to three times with
  exponential backoff and jitter. A 429 `Retry-After` header is honored.
  HTTP 400, 401, and 403 errors are not retried. Exhausted timeouts return
  HTTP 504; other provider errors return HTTP 502.
- Every provider request emits a JSON usage log with prompt version, model,
  token counts, duration, and whether repair was needed. Retries produce
  separate records.
- Set `LLM_ENABLED=false` to skip model calls and return the deterministic
  schema-valid fallback. Stub mode and the kill switch produce no provider
  call logs.

## Tests and privacy

Run the automated tests with:

```powershell
python -m pytest -q
```

`.env` and `logs/quarantine.jsonl` are git-ignored. Quarantine logs can contain
user messages; do not commit them. Never put a real provider key in
`.env.example`.
