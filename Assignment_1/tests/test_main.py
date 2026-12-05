import pytest
from fastapi.testclient import TestClient

import main
from main import Task


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setattr(
        main,
        "tasks",
        [
            Task(id=1, title="Learn Python", done=True),
            Task(id=2, title="Build an API", done=True),
            Task(id=3, title="Try Swagger UI", done=True),
        ],
    )
    return TestClient(main.app)


def test_root_health_and_list_tasks(client: TestClient) -> None:
    assert client.get("/").json()["name"] == "Task API"
    assert client.get("/health").json() == {"status": "ok"}
    assert len(client.get("/tasks").json()) == 3


def test_openapi_lists_all_task_routes(client: TestClient) -> None:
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
    assert set(paths["/stats"]) == {"get"}
    assert set(paths["/reset"]) == {"post"}


def test_task_filters_and_search_can_be_combined(client: TestClient) -> None:
    main.tasks[0] = Task(id=1, title="Learn Python", done=False)

    done_tasks = client.get("/tasks", params={"done": "true"}).json()
    open_tasks = client.get("/tasks", params={"done": "false"}).json()
    matching_tasks = client.get(
        "/tasks",
        params={"done": "false", "search": "PYTHON"},
    ).json()

    assert [task["id"] for task in done_tasks] == [2, 3]
    assert [task["id"] for task in open_tasks] == [1]
    assert [task["id"] for task in matching_tasks] == [1]


def test_stats_counts_total_done_and_open_tasks(client: TestClient) -> None:
    main.tasks[1] = Task(id=2, title="Build an API", done=False)

    assert client.get("/stats").json() == {"total": 3, "done": 2, "open": 1}


def test_reset_restores_the_seed_tasks(client: TestClient) -> None:
    client.post("/tasks", json={"title": "Temporary task"})
    client.delete("/tasks/1")

    response = client.post("/reset")

    assert response.status_code == 200
    assert response.json() == [
        {"id": 1, "title": "Learn Python", "done": False},
        {"id": 2, "title": "Build an API", "done": False},
        {"id": 3, "title": "Try Swagger UI", "done": True},
    ]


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


@pytest.mark.parametrize(
    "body",
    [{}, {"title": ""}, {"title": "   "}, {"title": 42}],
)
def test_invalid_create_returns_400(client: TestClient, body: dict) -> None:
    response = client.post("/tasks", json=body)
    assert response.status_code == 400
    assert "error" in response.json()


@pytest.mark.parametrize("body", [{}, {"title": ""}, {"done": None}])
def test_invalid_update_returns_400(client: TestClient, body: dict) -> None:
    response = client.put("/tasks/1", json=body)
    assert response.status_code == 400
    assert "error" in response.json()


def test_missing_task_returns_404_error_json(client: TestClient) -> None:
    response = client.get("/tasks/99")
    assert response.status_code == 404
    assert response.json() == {"error": "Task 99 not found"}

    
