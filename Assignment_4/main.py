import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path
from typing import AsyncIterator

import httpx
import uvicorn
from dotenv import load_dotenv
from fastapi import Depends, FastAPI, HTTPException, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, field_validator
from supabase import (
    AuthApiError,
    AuthInvalidCredentialsError,
    AuthRetryableError,
    AuthWeakPasswordError,
    Client,
    create_client,
)

load_dotenv(Path(__file__).with_name(".env"))
logging.basicConfig(level=logging.INFO)

logger = logging.getLogger(__name__)


class AuthCredentials(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: str
    password: str

    @field_validator("email")
    @classmethod
    def email_must_not_be_empty(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("email must not be empty")
        return value

    @field_validator("password")
    @classmethod
    def password_must_not_be_empty(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("password must not be empty")
        return value


def get_supabase(request: Request) -> Client:
    return request.app.state.supabase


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


@app.exception_handler(RequestValidationError)
async def handle_invalid_request(
    request: Request, exc: RequestValidationError
) -> JSONResponse:
    error = exc.errors()[0]
    location = ".".join(str(part) for part in error["loc"] if part != "body")
    message = error["msg"]
    detail = f"{location}: {message}" if location else message
    return JSONResponse(status_code=400, content={"error": detail})


@app.exception_handler(HTTPException)
async def handle_http_error(request: Request, exc: HTTPException) -> JSONResponse:
    return JSONResponse(
        status_code=exc.status_code,
        content={"error": str(exc.detail)},
        headers=exc.headers,
    )


@app.get("/health", summary="Check API setup")
def read_health(request: Request) -> dict[str, str]:
    client: Client = request.app.state.supabase
    return {
        "status": "ok",
        "supabase": "initialized" if client else "unavailable",
    }


@app.post(
    "/auth/signup",
    status_code=status.HTTP_201_CREATED,
    summary="Create an account",
    responses={400: {"description": "Invalid signup details"}},
)
def sign_up(
    credentials: AuthCredentials,
    client: Client = Depends(get_supabase),
) -> dict[str, object]:
    try:
        response = client.auth.sign_up(
            {"email": credentials.email, "password": credentials.password}
        )
    except AuthRetryableError as error:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Supabase authentication service unavailable",
        ) from error
    except (AuthApiError, AuthWeakPasswordError) as error:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=error.message,
        ) from error

    if response.user is None:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Supabase did not return a user",
        )
    return response.user.model_dump(mode="json", exclude_none=True)


@app.post(
    "/auth/login",
    summary="Log in and receive tokens",
    responses={
        400: {"description": "Invalid login request"},
        401: {"description": "Invalid login credentials"},
    },
)
def log_in(
    credentials: AuthCredentials,
    client: Client = Depends(get_supabase),
) -> dict[str, object]:
    try:
        response = client.auth.sign_in_with_password(
            {"email": credentials.email, "password": credentials.password}
        )
    except AuthRetryableError as error:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Supabase authentication service unavailable",
        ) from error
    except (AuthApiError, AuthInvalidCredentialsError) as error:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid login credentials",
        ) from error

    if response.user is None or response.session is None:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Supabase did not return a login session",
        )
    return {
        "user": response.user.model_dump(mode="json", exclude_none=True),
        "access_token": response.session.access_token,
        "refresh_token": response.session.refresh_token,
        "token_type": response.session.token_type,
    }


if __name__ == "__main__":
    uvicorn.run(
        "main:app",
        host="127.0.0.1",
        port=int(os.getenv("PORT", "8000")),
        reload=True,
    )
