"""One-call Ollama smoke test, kept separate from the FastAPI application."""

import os
from pathlib import Path

from dotenv import load_dotenv
from openai import OpenAI


load_dotenv(Path(__file__).resolve().parents[2] / ".env")

client = OpenAI(
    base_url=os.environ.get("LLM_BASE_URL", "http://localhost:11434/v1"),
    api_key=os.environ.get("LLM_API_KEY", "ollama"),
)
response = client.chat.completions.create(
    model=os.environ.get("LLM_MODEL", "gemma3:1b"),
    messages=[{"role": "user", "content": "Reply with exactly the word: ready"}],
)
print(response.choices[0].message.content)
