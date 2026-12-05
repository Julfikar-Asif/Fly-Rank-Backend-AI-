import sqlite3
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import main


@pytest.fixture
def client(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[TestClient]:
    database_path = tmp_path / "tasks.db"
    monkeypatch.setattr(main, "DATABASE_PATH", database_path)
    with TestClient(main.app) as test_client:
        yield test_client


def test_startup_creates_database_and_seeds_tasks(client: TestClient) -> None:
    assert main.DATABASE_PATH.exists()
    assert client.get("/tasks").json() == [
        {"id": 1, "title": "Learn Python", "done": False},
        {"id": 2, "title": "Build an API", "done": False},
        {"id": 3, "title": "Try Swagger UI", "done": True},
    ]


def test_data_persists_across_application_restarts(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    database_path = tmp_path / "tasks.db"
    monkeypatch.setattr(main, "DATABASE_PATH", database_path)

    with TestClient(main.app) as first_client:
        response = first_client.post("/tasks", json={"title": "Persistent task"})
        assert response.status_code == 201

    with TestClient(main.app) as second_client:
        tasks = second_client.get("/tasks").json()

    assert len(tasks) == 4
    assert tasks[-1] == {
        "id": 4,
        "title": "Persistent task",
        "done": False,
    }


def test_root_health_and_openapi_routes(client: TestClient) -> None:
    assert client.get("/").json()["name"] == "Task API"
    assert client.get("/health").json() == {"status": "ok"}

    paths = client.get("/openapi.json").json()["paths"]
    assert set(paths) == {
        "/",
        "/health",
        "/tasks",
        "/tasks/{task_id}",
        "/stats",
        "/reset",
    }
    assert set(paths["/tasks"]) == {"get", "post"}
    assert set(paths["/tasks/{task_id}"]) == {"get", "put", "delete"}


def test_list_filter_and_search_use_database_queries(client: TestClient) -> None:
    done_tasks = client.get("/tasks", params={"done": "true"}).json()
    matching_tasks = client.get(
        "/tasks",
        params={"done": "false", "search": "PYTHON"},
    ).json()

    assert [task["id"] for task in done_tasks] == [3]
    assert [task["id"] for task in matching_tasks] == [1]


def test_search_treats_like_wildcards_as_literal_characters(
    client: TestClient,
) -> None:
    client.post("/tasks", json={"title": "100% complete"})
    client.post("/tasks", json={"title": "100 percent complete"})

    matches = client.get("/tasks", params={"search": "%"}).json()

    assert [task["title"] for task in matches] == ["100% complete"]


def test_stats_are_calculated_from_sqlite(client: TestClient) -> None:
    assert client.get("/stats").json() == {"total": 3, "done": 1, "open": 2}


def test_manual_database_update_is_visible_through_api(
    client: TestClient,
) -> None:
    with sqlite3.connect(main.DATABASE_PATH) as connection:
        connection.execute("UPDATE tasks SET done = 1 WHERE id = 1")

    assert client.get("/tasks/1").json() == {
        "id": 1,
        "title": "Learn Python",
        "done": True,
    }


def test_full_task_crud_cycle(client: TestClient) -> None:
    created = client.post("/tasks", json={"title": "Buy milk"})
    assert created.status_code == 201
    assert created.json() == {"id": 4, "title": "Buy milk", "done": False}

    updated = client.put("/tasks/4", json={"done": True})
    assert updated.status_code == 200
    assert updated.json() == {"id": 4, "title": "Buy milk", "done": True}

    deleted = client.delete("/tasks/4")
    assert deleted.status_code == 204
    assert deleted.content == b""
    assert client.get("/tasks/4").status_code == 404


def test_reset_restores_example_tasks(client: TestClient) -> None:
    client.post("/tasks", json={"title": "Temporary task"})
    client.delete("/tasks/1")

    response = client.post("/reset")

    assert response.status_code == 200
    assert response.json() == [
        {"id": 1, "title": "Learn Python", "done": False},
        {"id": 2, "title": "Build an API", "done": False},
        {"id": 3, "title": "Try Swagger UI", "done": True},
    ]


@pytest.mark.parametrize(
    "body",
    [{}, {"title": ""}, {"title": "   "}, {"title": 42}],
)
def test_invalid_create_returns_400(
    client: TestClient,
    body: dict[str, object],
) -> None:
    response = client.post("/tasks", json=body)
    assert response.status_code == 400
    assert "error" in response.json()


@pytest.mark.parametrize(
    "body",
    [{}, {"title": ""}, {"done": None}],
)
def test_invalid_update_returns_400(
    client: TestClient,
    body: dict[str, object],
) -> None:
    response = client.put("/tasks/1", json=body)
    assert response.status_code == 400
    assert "error" in response.json()


@pytest.mark.parametrize("method", ["get", "put", "delete"])
def test_unknown_task_returns_404_with_json_error(
    client: TestClient,
    method: str,
) -> None:
    response = getattr(client, method)(
        "/tasks/99",
        **({"json": {"done": True}} if method == "put" else {}),
    )
    assert response.status_code == 404
    assert response.json() == {"error": "Task 99 not found"}
