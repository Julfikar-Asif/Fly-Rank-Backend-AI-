from fastapi import FastAPI, HTTPException, Query, Request, Response, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, field_validator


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


def seed_tasks() -> list[Task]:
    return [
        Task(id=1, title="Learn Python", done=False),
        Task(id=2, title="Build an API", done=False),
        Task(id=3, title="Try Swagger UI", done=True),
    ]


tasks = seed_tasks()

app = FastAPI(
    title="Task API",
    version="1.0",
    description="A small in-memory to-do API built step by step.",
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


def find_task(task_id: int) -> Task:
    for task in tasks:
        if task.id == task_id:
            return task
    raise HTTPException(
        status_code=status.HTTP_404_NOT_FOUND,
        detail=f"Task {task_id} not found",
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
    description="Combine the done and search query parameters to filter tasks.",
)
def list_tasks(
    done: bool | None = Query(default=None, description="Filter by completion status"),
    search: str | None = Query(default=None, description="Find words in task titles"),
) -> list[Task]:
    matching_tasks = tasks
    if done is not None:
        matching_tasks = [task for task in matching_tasks if task.done == done]

    search_term = search.strip().casefold() if search else ""
    if search_term:
        matching_tasks = [
            task for task in matching_tasks if search_term in task.title.casefold()
        ]
    return matching_tasks


@app.get("/stats", response_model=TaskStats, summary="Show task statistics")
def get_stats() -> TaskStats:
    completed = sum(task.done for task in tasks)
    return TaskStats(total=len(tasks), done=completed, open=len(tasks) - completed)


@app.post(
    "/reset",
    response_model=list[Task],
    summary="Restore the example tasks",
)
def reset_tasks() -> list[Task]:
    tasks[:] = seed_tasks()
    return tasks


@app.get(
    "/tasks/{task_id}",
    response_model=Task,
    summary="Get one task",
    responses={404: {"description": "Task not found"}},
)
def get_task(task_id: int) -> Task:
    return find_task(task_id)


@app.post(
    "/tasks",
    response_model=Task,
    status_code=status.HTTP_201_CREATED,
    summary="Create a task",
    responses={400: {"description": "Invalid task"}},
)
def create_task(task_data: TaskCreate) -> Task:
    next_id = max((task.id for task in tasks), default=0) + 1
    task = Task(id=next_id, title=task_data.title, done=False)
    tasks.append(task)
    return task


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
    task = find_task(task_id)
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

    updated_task = Task(
        id=task.id,
        title=updates.title if updates.title is not None else task.title,
        done=updates.done if updates.done is not None else task.done,
    )
    tasks[tasks.index(task)] = updated_task
    return updated_task


@app.delete(
    "/tasks/{task_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Delete a task",
    responses={404: {"description": "Task not found"}},
)

def delete_task(task_id: int) -> Response:
    task = find_task(task_id)
    tasks.remove(task)
    return Response(status_code=status.HTTP_204_NO_CONTENT)

