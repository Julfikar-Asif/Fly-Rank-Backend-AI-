from contextlib import asynccontextmanager
import os
from typing import AsyncIterator

from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from redis.asyncio import Redis

from models import Task, TaskCreate, TaskStats, TaskUpdate
from repository import TaskRepository, create_repository


def get_repository(request: Request) -> TaskRepository:
    return request.app.state.repository


@asynccontextmanager
async def lifespan(application: FastAPI) -> AsyncIterator[None]:
    repository = create_repository()
    repository.initialize()
    application.state.repository = repository
    redis_client = Redis.from_url(
        os.environ.get("REDIS_URL", "redis://redis:6379/0"),
        decode_responses=True,
    )
    try:
        await redis_client.ping()
        application.state.redis = redis_client
        yield
    finally:
        await redis_client.aclose()


app = FastAPI(
    title="Task API",
    version="1.0",
    description="A PostgreSQL-backed task API built with FastAPI.",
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
    repository: TaskRepository = Depends(get_repository),
) -> list[Task]:
    return repository.list_tasks(done, search)


@app.get("/tasks/{task_id}", response_model=Task, summary="Get one task")
def get_task(
    task_id: int,
    repository: TaskRepository = Depends(get_repository),
) -> Task:
    task = repository.get_task(task_id)
    if task is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Task {task_id} not found",
        )
    return task


@app.post(
    "/tasks",
    response_model=Task,
    status_code=status.HTTP_201_CREATED,
    summary="Create a task",
    responses={400: {"description": "Invalid task"}},
)
def create_task(
    task_data: TaskCreate,
    repository: TaskRepository = Depends(get_repository),
) -> Task:
    return repository.create_task(task_data.title)


@app.put(
    "/tasks/{task_id}",
    response_model=Task,
    summary="Update a task",
    responses={
        400: {"description": "Invalid task update"},
        404: {"description": "Task not found"},
    },
)
def update_task(
    task_id: int,
    updates: TaskUpdate,
    repository: TaskRepository = Depends(get_repository),
) -> Task:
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

    task = repository.update_task(task_id, updates.title, updates.done)
    if task is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Task {task_id} not found",
        )
    return task


@app.delete(
    "/tasks/{task_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Delete a task",
    responses={404: {"description": "Task not found"}},
)
def delete_task(
    task_id: int,
    repository: TaskRepository = Depends(get_repository),
) -> Response:
    if not repository.delete_task(task_id):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Task {task_id} not found",
        )
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@app.get("/stats", response_model=TaskStats, summary="Show task statistics")
def get_stats(
    repository: TaskRepository = Depends(get_repository),
) -> TaskStats:
    return repository.get_stats()


@app.post("/reset", response_model=list[Task], summary="Restore the example tasks")
def reset_tasks(
    repository: TaskRepository = Depends(get_repository),
) -> list[Task]:
    return repository.reset_tasks()
