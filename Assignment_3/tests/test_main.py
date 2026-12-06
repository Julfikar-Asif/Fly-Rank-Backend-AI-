from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

import main
from models import Task, TaskStats


class InMemoryTaskRepository:
    def __init__(self) -> None:
        self.tasks = [
            Task(id=1, title="Learn Python", done=False),
            Task(id=2, title="Build an API", done=False),
            Task(id=3, title="Try Swagger UI", done=True),
        ]

    def initialize(self) -> None:
        return None

    def list_tasks(self, done: bool | None, search: str | None) -> list[Task]:
        results = self.tasks
        if done is not None:
            results = [task for task in results if task.done == done]
        if search:
            term = search.strip().casefold()
            if term:
                results = [task for task in results if term in task.title.casefold()]
        return results.copy()

    def get_task(self, task_id: int) -> Task | None:
        return next((task for task in self.tasks if task.id == task_id), None)

    def create_task(self, title: str) -> Task:
        next_id = max((task.id for task in self.tasks), default=0) + 1
        task = Task(id=next_id, title=title, done=False)
        self.tasks.append(task)
        return task

    def update_task(
        self,
        task_id: int,
        title: str | None,
        done: bool | None,
    ) -> Task | None:
        task = self.get_task(task_id)
        if task is None:
            return None
        updated = Task(
            id=task.id,
            title=title if title is not None else task.title,
            done=done if done is not None else task.done,
        )
        self.tasks[self.tasks.index(task)] = updated
        return updated

    def delete_task(self, task_id: int) -> bool:
        task = self.get_task(task_id)
        if task is None:
            return False
        self.tasks.remove(task)
        return True

    def get_stats(self) -> TaskStats:
        done_count = sum(task.done for task in self.tasks)
        return TaskStats(
            total=len(self.tasks),
            done=done_count,
            open=len(self.tasks) - done_count,
        )

    def reset_tasks(self) -> list[Task]:
        self.__init__()
        return self.tasks.copy()


class FakeRedis:
    def __init__(self) -> None:
        self.ping_called = False
        self.closed = False

    async def ping(self) -> bool:
        self.ping_called = True
        return True

    async def aclose(self) -> None:
        self.closed = True


@pytest.fixture
def repository(monkeypatch: pytest.MonkeyPatch) -> InMemoryTaskRepository:
    test_repository = InMemoryTaskRepository()
    monkeypatch.setattr(main, "create_repository", lambda: test_repository)
    return test_repository


@pytest.fixture
def fake_redis(monkeypatch: pytest.MonkeyPatch) -> FakeRedis:
    test_redis = FakeRedis()
    monkeypatch.setattr(main.Redis, "from_url", lambda *args, **kwargs: test_redis)
    return test_redis


@pytest.fixture
def client(
    repository: InMemoryTaskRepository,
    fake_redis: FakeRedis,
) -> Iterator[TestClient]:
    with TestClient(main.app) as test_client:
        yield test_client
    assert fake_redis.closed


def test_routes_and_openapi_remain_the_same(client: TestClient) -> None:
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


def test_startup_pings_redis(fake_redis: FakeRedis, client: TestClient) -> None:
    assert fake_redis.ping_called


def test_task_crud_cycle_keeps_response_contract(client: TestClient) -> None:
    created = client.post("/tasks", json={"title": "Buy milk"})
    assert created.status_code == 201
    assert created.json() == {"id": 4, "title": "Buy milk", "done": False}

    updated = client.put("/tasks/4", json={"done": True})
    assert updated.status_code == 200
    assert updated.json() == {"id": 4, "title": "Buy milk", "done": True}

    deleted = client.delete("/tasks/4")
    assert deleted.status_code == 204
    assert deleted.content == b""
    assert client.get("/tasks/4").json() == {"error": "Task 4 not found"}


def test_filters_stats_and_reset(client: TestClient) -> None:
    assert [task["id"] for task in client.get("/tasks?done=true").json()] == [3]
    assert client.get("/tasks?search=python").json()[0]["id"] == 1
    assert client.get("/stats").json() == {"total": 3, "done": 1, "open": 2}

    client.post("/tasks", json={"title": "Temporary"})
    reset = client.post("/reset")
    assert reset.status_code == 200
    assert [task["id"] for task in reset.json()] == [1, 2, 3]
    assert client.post("/tasks", json={"title": "After reset"}).json()["id"] == 4


@pytest.mark.parametrize(
    "body",
    [{}, {"title": ""}, {"title": "  "}, {"title": 42}],
)
def test_invalid_create_returns_400(
    client: TestClient,
    body: dict[str, object],
) -> None:
    response = client.post("/tasks", json=body)
    assert response.status_code == 400
    assert "error" in response.json()


@pytest.mark.parametrize("body", [{}, {"title": ""}, {"done": None}])
def test_invalid_update_returns_400(
    client: TestClient,
    body: dict[str, object],
) -> None:
    response = client.put("/tasks/1", json=body)
    assert response.status_code == 400
    assert "error" in response.json()


def test_unknown_task_returns_404_for_each_item_route(
    client: TestClient,
) -> None:
    assert client.get("/tasks/99").status_code == 404
    assert client.put("/tasks/99", json={"done": True}).status_code == 404
    assert client.delete("/tasks/99").status_code == 404
