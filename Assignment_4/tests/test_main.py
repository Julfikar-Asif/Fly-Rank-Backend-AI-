from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from supabase import AuthApiError

import main


class FakeUser:
    def model_dump(self, **kwargs) -> dict[str, str]:
        return {"id": "user-123", "email": "learner@example.com"}


class FakeAuth:
    def __init__(
        self,
        *,
        signup_result=None,
        signup_error=None,
        login_result=None,
        login_error=None,
    ):
        self.signup_result = signup_result
        self.signup_error = signup_error
        self.login_result = login_result
        self.login_error = login_error
        self.signup_credentials = None
        self.login_credentials = None

    def sign_up(self, credentials):
        self.signup_credentials = credentials
        if self.signup_error:
            raise self.signup_error
        return self.signup_result

    def sign_in_with_password(self, credentials):
        self.login_credentials = credentials
        if self.login_error:
            raise self.login_error
        return self.login_result


def create_test_client(monkeypatch, auth: FakeAuth) -> TestClient:
    monkeypatch.setenv("SUPABASE_URL", "https://example.supabase.co")
    monkeypatch.setenv("SUPABASE_KEY", "sb_publishable_test-key")

    async def skip_network_check(url: str, key: str) -> None:
        return None

    monkeypatch.setattr(main, "check_supabase_connection", skip_network_check)
    monkeypatch.setattr(
        main,
        "create_client",
        lambda url, key: SimpleNamespace(auth=auth),
    )
    return TestClient(main.app)


def test_health_reports_initialized_supabase_client(monkeypatch) -> None:
    with create_test_client(monkeypatch, FakeAuth()) as client:
        response = client.get("/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok", "supabase": "initialized"}


def test_signup_returns_user_with_created_status(monkeypatch) -> None:
    auth = FakeAuth(signup_result=SimpleNamespace(user=FakeUser()))

    with create_test_client(monkeypatch, auth) as client:
        response = client.post(
            "/auth/signup",
            json={"email": "learner@example.com", "password": "safe-password"},
        )

    assert response.status_code == 201
    assert response.json() == {"id": "user-123", "email": "learner@example.com"}
    assert auth.signup_credentials == {
        "email": "learner@example.com",
        "password": "safe-password",
    }


def test_signup_returns_supabase_auth_error(monkeypatch) -> None:
    auth = FakeAuth(
        signup_error=AuthApiError("Password is too weak", 400, "weak_password")
    )

    with create_test_client(monkeypatch, auth) as client:
        response = client.post(
            "/auth/signup",
            json={"email": "learner@example.com", "password": "weak"},
        )

    assert response.status_code == 400
    assert response.json() == {"error": "Password is too weak"}


@pytest.mark.parametrize(
    "payload",
    [
        {"password": "safe-password"},
        {"email": "  ", "password": "safe-password"},
        {"email": "learner@example.com", "password": ""},
    ],
)
def test_signup_rejects_missing_or_empty_credentials(monkeypatch, payload) -> None:
    with create_test_client(monkeypatch, FakeAuth()) as client:
        response = client.post("/auth/signup", json=payload)

    assert response.status_code == 400
    assert "error" in response.json()


def test_login_returns_user_and_tokens(monkeypatch) -> None:
    auth = FakeAuth(
        login_result=SimpleNamespace(
            user=FakeUser(),
            session=SimpleNamespace(
                access_token="access-token",
                refresh_token="refresh-token",
                token_type="bearer",
            ),
        )
    )

    with create_test_client(monkeypatch, auth) as client:
        response = client.post(
            "/auth/login",
            json={"email": "learner@example.com", "password": "safe-password"},
        )

    assert response.status_code == 200
    assert response.json() == {
        "user": {"id": "user-123", "email": "learner@example.com"},
        "access_token": "access-token",
        "refresh_token": "refresh-token",
        "token_type": "bearer",
    }
    assert auth.login_credentials == {
        "email": "learner@example.com",
        "password": "safe-password",
    }


def test_login_rejects_invalid_supabase_credentials(monkeypatch) -> None:
    auth = FakeAuth(login_error=AuthApiError("bad credentials", 400, None))

    with create_test_client(monkeypatch, auth) as client:
        response = client.post(
            "/auth/login",
            json={"email": "learner@example.com", "password": "wrong-password"},
        )

    assert response.status_code == 401
    assert response.json() == {"error": "Invalid login credentials"}


def test_startup_fails_when_supabase_configuration_is_missing(
    monkeypatch,
) -> None:
    monkeypatch.delenv("SUPABASE_URL", raising=False)
    monkeypatch.delenv("SUPABASE_KEY", raising=False)

    try:
        with TestClient(main.app):
            raise AssertionError("Startup should fail without Supabase settings")
    except RuntimeError as error:
        assert "SUPABASE_URL, SUPABASE_KEY" in str(error)
