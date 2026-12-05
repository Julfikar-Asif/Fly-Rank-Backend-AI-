from contextlib import asynccontextmanager, contextmanager
import sqlite3
from pathlib import Path
from typing import AsyncIterator, Iterator

from fastapi import FastAPI, HTTPException, Query, Request, Response, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, field_validator


DATABASE_PATH = Path(__file__).with_name("tasks.db")
SEED_TASKS = (
    (1, "Learn Python", 0),
    (2, "Build an API", 0),
    (3, "Try Swagger UI", 1),
)


class Task(BaseModel):
    id: int
    title: str
    done: bool


class TaskCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str

    @field_validator("title")
    @classmethod
    def title_must_not_be_empty(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("title must not be empty")
        return value


class TaskUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str | None = None
    done: bool | None = None

    @field_validator("title")
    @classmethod
    def title_must_not_be_empty(cls, value: str | None) -> str | None:
        if value is not None:
            value = value.strip()
            if not value:
                raise ValueError("title must not be empty")
        return value


class TaskStats(BaseModel):
    total: int
    done: int
    open: int


@contextmanager
def database_connection() -> Iterator[sqlite3.Connection]:
    connection = sqlite3.connect(DATABASE_PATH)
    connection.row_factory = sqlite3.Row
    try:
        with connection:
            yield connection
    finally:
        connection.close()


def insert_seed_tasks(connection: sqlite3.Connection) -> None:
    connection.executemany(
        "INSERT INTO tasks (id, title, done) VALUES (?, ?, ?)",
        SEED_TASKS,
    )


def initialize_database() -> None:
    with database_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS tasks (
                id INTEGER PRIMARY KEY,
                title TEXT NOT NULL,
                done INTEGER NOT NULL CHECK (done IN (0, 1))
            )
            """
        )
        task_count = connection.execute(
            "SELECT COUNT(*) AS total FROM tasks"
        ).fetchone()
        if task_count is None:
            raise RuntimeError("Could not count tasks during database setup")
        if task_count["total"] == 0:
            insert_seed_tasks(connection)


def task_from_row(row: sqlite3.Row) -> Task:
    return Task(id=row["id"], title=row["title"], done=bool(row["done"]))


def find_task(connection: sqlite3.Connection, task_id: int) -> Task:
    row = connection.execute(
        "SELECT id, title, done FROM tasks WHERE id = ?",
        (task_id,),
    ).fetchone()
    if row is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Task {task_id} not found",
        )
    return task_from_row(row)


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    initialize_database()
    yield


app = FastAPI(
    title="Task API",
    version="1.0",
    description="A SQLite-backed task API built with FastAPI.",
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


@app.get("/", summary="Describe the API")
def read_root() -> dict[str, object]:
    return {
        "name": "Task API",
        "version": "1.0",
        "endpoints": ["/tasks"],
    }


@app.get("/health", summary="Check server health")
def read_health() -> dict[str, str]:
    return {"status": "ok"}


@app.get(
    "/tasks",
    response_model=list[Task],
    summary="List and filter tasks",
    description="Filter tasks by completion status and search their titles.",
)
def list_tasks(
    done: bool | None = Query(default=None, description="Filter by completion status"),
    search: str | None = Query(default=None, description="Find words in task titles"),
) -> list[Task]:
    conditions: list[str] = []
    parameters: list[object] = []

    if done is not None:
        conditions.append("done = ?")
        parameters.append(int(done))

    search_term = search.strip() if search else ""
    if search_term:
        escaped_term = (
            search_term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        )
        conditions.append("title LIKE ? ESCAPE '\\' COLLATE NOCASE")
        parameters.append(f"%{escaped_term}%")

    query = "SELECT id, title, done FROM tasks"
    if conditions:
        query += " WHERE " + " AND ".join(conditions)
    query += " ORDER BY id"

    with database_connection() as connection:
        rows = connection.execute(query, parameters).fetchall()
    return [task_from_row(row) for row in rows]


@app.get("/tasks/{task_id}", response_model=Task, summary="Get one task")
def get_task(task_id: int) -> Task:
    with database_connection() as connection:
        return find_task(connection, task_id)


@app.post(
    "/tasks",
    response_model=Task,
    status_code=status.HTTP_201_CREATED,
    summary="Create a task",
    responses={400: {"description": "Invalid task"}},
)
def create_task(task_data: TaskCreate) -> Task:
    with database_connection() as connection:
        cursor = connection.execute(
            "INSERT INTO tasks (title, done) VALUES (?, ?)",
            (task_data.title, 0),
        )
        task_id = cursor.lastrowid
        if task_id is None:
            raise RuntimeError("SQLite did not return an ID for the new task")
        return Task(id=task_id, title=task_data.title, done=False)


@app.put(
    "/tasks/{task_id}",
    response_model=Task,
    summary="Update a task",
    responses={
        400: {"description": "Invalid task update"},
        404: {"description": "Task not found"},
    },
)
def update_task(task_id: int, updates: TaskUpdate) -> Task:
    if not updates.model_fields_set:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Provide a title or done value to update",
        )
    if "title" in updates.model_fields_set and updates.title is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="title must be text",
        )
    if "done" in updates.model_fields_set and updates.done is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="done must be true or false",
        )

    with database_connection() as connection:
        existing_task = find_task(connection, task_id)
        title = updates.title if updates.title is not None else existing_task.title
        done = updates.done if updates.done is not None else existing_task.done
        connection.execute(
            "UPDATE tasks SET title = ?, done = ? WHERE id = ?",
            (title, int(done), task_id),
        )
        return find_task(connection, task_id)


@app.delete(
    "/tasks/{task_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Delete a task",
    responses={404: {"description": "Task not found"}},
)
def delete_task(task_id: int) -> Response:
    with database_connection() as connection:
        find_task(connection, task_id)
        connection.execute("DELETE FROM tasks WHERE id = ?", (task_id,))
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@app.get("/stats", response_model=TaskStats, summary="Show task statistics")
def get_stats() -> TaskStats:
    with database_connection() as connection:
        row = connection.execute(
            """
            SELECT COUNT(*) AS total, COALESCE(SUM(done), 0) AS done
            FROM tasks
            """
        ).fetchone()
    if row is None:
        raise RuntimeError("Could not calculate task statistics")
    total = row["total"]
    completed = row["done"]
    return TaskStats(total=total, done=completed, open=total - completed)


@app.post("/reset", response_model=list[Task], summary="Restore the example tasks")
def reset_tasks() -> list[Task]:
    with database_connection() as connection:
        connection.execute("DELETE FROM tasks")
        insert_seed_tasks(connection)
        rows = connection.execute(
            "SELECT id, title, done FROM tasks ORDER BY id"
        ).fetchall()
    return [task_from_row(row) for row in rows]
