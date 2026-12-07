from fastapi.testclient import TestClient

import main


def test_health_reports_initialized_supabase_client(monkeypatch) -> None:
    monkeypatch.setenv("SUPABASE_URL", "https://example.supabase.co")
    monkeypatch.setenv("SUPABASE_KEY", "sb_publishable_test-key")

    async def skip_network_check(url: str, key: str) -> None:
        return None

    monkeypatch.setattr(main, "check_supabase_connection", skip_network_check)

    with TestClient(main.app) as client:
        response = client.get("/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok", "supabase": "initialized"}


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
