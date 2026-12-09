import logging
import os
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import AsyncIterator

import httpx
import uvicorn
from dotenv import load_dotenv
from fastapi import Depends, FastAPI, HTTPException, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, ConfigDict, field_validator
from supabase import (
    AuthApiError,
    AuthInvalidCredentialsError,
    AuthRetryableError,
    AuthWeakPasswordError,
    Client,
    create_client,
)
from supabase_auth.types import User

# Load settings from the .env file beside this script without overriding existing
# environment variables (useful when the app is deployed with environment config).
load_dotenv(Path(__file__).with_name(".env"))
logging.basicConfig(level=logging.INFO)

logger = logging.getLogger(__name__)


class AuthCredentials(BaseModel):
    # Reject unexpected fields so clients cannot silently send misspelled input.
    model_config = ConfigDict(extra="forbid")

    email: str
    password: str

    @field_validator("email")
    @classmethod
    def email_must_not_be_empty(cls, value: str) -> str:
        # Strip whitespace before checking so "   " is treated as empty.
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


@dataclass(frozen=True)
class AuthenticatedUser:
    """A verified Supabase user and the access token used to authenticate."""

    user: User
    access_token: str


# FastAPI uses this scheme to show the Swagger Authorize button and route locks.
# auto_error=False lets the dependency below keep returning the API's 401 JSON.
bearer_auth = HTTPBearer(
    scheme_name="BearerAuth",
    bearerFormat="JWT",
    description="Enter your Supabase access token.",
    auto_error=False,
)


def get_supabase(request: Request) -> Client:
    # FastAPI dependencies use this helper to share the startup-created client.
    return request.app.state.supabase


def get_authenticated_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_auth),
    client: Client = Depends(get_supabase),
) -> AuthenticatedUser:
    """Require a Bearer token and verify it once for any protected route."""
    if credentials is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Access token required",
        )

    access_token = credentials.credentials
    if not access_token or access_token.strip() != access_token or any(
        character.isspace() for character in access_token
    ):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Access token required",
        )

    try:
        # Supabase validates the JWT and returns the account linked to it.
        response = client.auth.get_user(access_token)
    except AuthRetryableError as error:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Supabase authentication service unavailable",
        ) from error
    except AuthInvalidCredentialsError as error:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired token",
        ) from error
    except AuthApiError as error:
        if error.status in {400, 401, 403}:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid or expired token",
            ) from error
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Supabase authentication service unavailable",
        ) from error

    if response is None or response.user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired token",
        )

    return AuthenticatedUser(user=response.user, access_token=access_token)


async def check_supabase_connection(url: str, key: str) -> None:
    # Check Supabase before accepting requests, and fail startup on network/API errors.
    async with httpx.AsyncClient(timeout=10.0) as http_client:
        response = await http_client.get(
            f"{url.rstrip('/')}/auth/v1/health",
            headers={"apikey": key},
        )
        response.raise_for_status()


@asynccontextmanager
async def lifespan(application: FastAPI) -> AsyncIterator[None]:
    # Lifespan code before yield runs once at startup; code after it would run at shutdown.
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
    # Store one client on app.state so route dependencies can reuse it.
    application.state.supabase = create_client(supabase_url, supabase_key)
    logger.info("Server running and connected to Supabase")
    yield


# FastAPI uses this object to register routes and generate the /docs interface.
app = FastAPI(
    title="Assignment 4 - Supabase Auth",
    version="1.0.0",
    description=(
        "Authentication API using Supabase. Use the Swagger Authorize button "
        "to send an access token to protected routes."
    ),
    lifespan=lifespan,
)


@app.exception_handler(RequestValidationError)
async def handle_invalid_request(
    request: Request, exc: RequestValidationError
) -> JSONResponse:
    # Convert FastAPI/Pydantic's default 422 response to the assignment's 400 format.
    error = exc.errors()[0]
    location = ".".join(str(part) for part in error["loc"] if part != "body")
    message = error["msg"]
    detail = f"{location}: {message}" if location else message
    return JSONResponse(status_code=400, content={"error": detail})


@app.exception_handler(HTTPException)
async def handle_http_error(request: Request, exc: HTTPException) -> JSONResponse:
    # Keep route errors consistent by returning a JSON object with an "error" key.
    return JSONResponse(
        status_code=exc.status_code,
        content={"error": str(exc.detail)},
        headers=exc.headers,
    )


@app.get("/health", summary="Check API setup")
def read_health(request: Request) -> dict[str, str]:
    # This route confirms startup initialized the Supabase client.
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
    # Depends(get_supabase) gives this route the shared client; Supabase handles
    # password storage and account creation rather than this API storing passwords.
    try:
        response = client.auth.sign_up(
            {"email": credentials.email, "password": credentials.password}
        )
    except AuthRetryableError as error:
        # A temporary upstream failure is different from invalid user input.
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
        # Treat an unexpected/missing upstream result as a server-side failure.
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
    # Supabase checks the credentials and returns a user session containing JWTs.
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
        # The access token is sent on protected requests; the refresh token can be
        # used by clients to obtain a replacement access token.
        "user": response.user.model_dump(mode="json", exclude_none=True),
        "access_token": response.session.access_token,
        "refresh_token": response.session.refresh_token,
        "token_type": response.session.token_type,
    }


@app.get(
    "/public/info",
    summary="Read public information",
)
def read_public_info() -> dict[str, str]:
    """Return public content without requiring an Authorization header."""
    return {"message": "Welcome stranger! This info is public."}


@app.get(
    "/protected/profile",
    summary="Read a protected profile",
    responses={
        401: {"description": "The access token is missing, invalid, or expired"},
        502: {"description": "Supabase authentication service unavailable"},
    },
)
def read_protected_profile(
    authenticated: AuthenticatedUser = Depends(get_authenticated_user),
) -> dict[str, object]:
    # This route runs only after get_authenticated_user has verified the token.
    user = authenticated.user
    # Return only the profile fields requested; do not expose metadata or tokens.
    return {
        "id": user.id,
        "email": user.email,
        "created_at": user.created_at,
    }


@app.get(
    "/protected/dashboard",
    summary="Read the protected dashboard",
    responses={
        401: {"description": "A valid Bearer token is required"},
        502: {"description": "Supabase authentication service unavailable"},
    },
)
def read_protected_dashboard(
    authenticated: AuthenticatedUser = Depends(get_authenticated_user),
) -> dict[str, str]:
    # This second protected route demonstrates that the same dependency is reusable.
    return {
        "message": "Welcome to the protected dashboard.",
        "user_id": authenticated.user.id,
    }


@app.post(
    "/auth/logout",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Log out the authenticated user",
    responses={
        401: {"description": "A valid Bearer token is required"},
        502: {"description": "Supabase authentication service unavailable"},
    },
)
def log_out(
    authenticated: AuthenticatedUser = Depends(get_authenticated_user),
    client: Client = Depends(get_supabase),
) -> Response:
    try:
        # Use the request's verified JWT instead of a session stored on the shared client.
        client.auth.admin.sign_out(authenticated.access_token)
    except AuthRetryableError as error:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Supabase authentication service unavailable",
        ) from error
    except AuthInvalidCredentialsError as error:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired token",
        ) from error
    except AuthApiError as error:
        if error.status == 404:
            # Supabase treats an already-removed session as successfully signed out.
            return Response(status_code=status.HTTP_204_NO_CONTENT)
        if error.status in {400, 401, 403}:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid or expired token",
            ) from error
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Supabase authentication service unavailable",
        ) from error

    return Response(status_code=status.HTTP_204_NO_CONTENT)


if __name__ == "__main__":
    # Allow `python main.py` for local development; PORT can override 8000.
    uvicorn.run(
        "main:app",
        host="127.0.0.1",
        port=int(os.getenv("PORT", "8000")),
        reload=True,
    )
