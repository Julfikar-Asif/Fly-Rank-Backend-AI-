# Task 6: Ollama-backed support triage API

This FastAPI service exposes `POST /triage`, which turns one support message
into a closed, validated JSON triage answer. It uses Ollama through the
OpenAI-compatible `/v1` endpoint. The same code can use another provider by
changing only `LLM_BASE_URL`, `LLM_API_KEY`, and `LLM_MODEL`.

## Setup

From this folder on Windows:

```powershell
py -3 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements-dev.txt
Copy-Item .env.example .env
python -m pytest
python main.py
```

For real Ollama calls, install Ollama and run:

```powershell
ollama run gemma3:1b
```

Set `LLM_MODE=ollama` in `.env`, then start the API. Leave `LLM_MODE=stub`
for deterministic tests that must not call a provider. Never commit `.env`;
it is excluded by this folder's `.gitignore`.

## API

Open `http://127.0.0.1:8000/docs`.

```powershell
curl.exe -X POST http://127.0.0.1:8000/triage `
  -H "Content-Type: application/json" `
  -d "{\"text\":\"The app crashes whenever I open settings.\"}"
```

The response contains `category`, `urgency`, `suggested_team`, `confidence`,
and `reason`. Input text must be 1-2000 characters. Invalid input is rejected
with a FastAPI 422 response.
