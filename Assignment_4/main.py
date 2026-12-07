import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path
from typing import AsyncIterator

import httpx
import uvicorn
from dotenv import load_dotenv
from fastapi import FastAPI, Request
from supabase import Client, create_client

load_dotenv(Path(__file__).with_name(".env"))
logging.basicConfig(level=logging.INFO)

logger = logging.getLogger(__name__)


async def check_supabase_connection(url: str, key: str) -> None:
    async with httpx.AsyncClient(timeout=10.0) as http_client:
        response = await http_client.get(
            f"{url.rstrip('/')}/auth/v1/health",
            headers={"apikey": key},
        )
        response.raise_for_status()


@asynccontextmanager
async def lifespan(application: FastAPI) -> AsyncIterator[None]:
    supabase_url = os.getenv("SUPABASE_URL")
    supabase_key = os.getenv("SUPABASE_KEY")
    if not supabase_url or not supabase_key:
        missing = []
        if not supabase_url:
            missing.append("SUPABASE_URL")
        if not supabase_key:
            missing.append("SUPABASE_KEY")
        raise RuntimeError(
            f"Missing required environment variables: {', '.join(missing)}"
        )

    await check_supabase_connection(supabase_url, supabase_key)
    application.state.supabase = create_client(supabase_url, supabase_key)
    logger.info("Server running and connected to Supabase")
    yield


app = FastAPI(
    title="Assignment 4 - Supabase Auth",
    version="1.0.0",
    description="Authentication API setup using Supabase.",
    lifespan=lifespan,
)


@app.get("/health", summary="Check API setup")
def read_health(request: Request) -> dict[str, str]:
    client: Client = request.app.state.supabase
    return {
        "status": "ok",
        "supabase": "initialized" if client else "unavailable",
    }


if __name__ == "__main__":
    uvicorn.run(
        "main:app",
        host="127.0.0.1",
        port=int(os.getenv("PORT", "8000")),
        reload=True,
    )
