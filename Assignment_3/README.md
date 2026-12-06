# Assignment 3: Task API with PostgreSQL and Docker

This project runs the Task API, PostgreSQL, and Redis together with Docker
Compose. PostgreSQL stores tasks in a named Docker volume, so task data
survives restarting both containers. Redis is health-checked and the app pings
it during startup.

## What changed from Assignment 2

Assignment 2 executes SQLite statements directly in its FastAPI route
functions; it did not yet have a separate service or repository layer. To
apply this assignment's storage-swap goal honestly, this version extracts
database operations into `PostgresTaskRepository` in `repository.py`. The
route paths, HTTP methods, request/response shapes, validation, and status
codes remain the same. The handlers now call the repository rather than
containing SQL. There was no pre-existing service layer to leave unchanged.

The schema and initial example rows are in `init.sql`. Docker runs this script
when it initializes a new PostgreSQL data volume.

## Start the stack

Install Docker Desktop and make sure its engine is running. In PowerShell,
from this directory:

```powershell
Copy-Item .env.example .env
docker compose up --build
```

Compose starts PostgreSQL, waits for its health check, then starts the API.
It also starts Redis and waits for its health check before starting the API.
Open <http://localhost:8000/docs> for Swagger UI. Stop the foreground stack
with **Ctrl+C**.

The `.env` file is local configuration and is git-ignored; `.env.example` is
the committed template. Change the local development password before using
this stack beyond your own computer.

## Persistence check

1. Start the stack and use `POST /tasks` in Swagger to create a task. Note its
   returned ID and title.
2. Stop the stack with **Ctrl+C**, then start it again with
   `docker compose up --build`.
3. Use `GET /tasks/{task_id}` and confirm the task is still present.
4. Stop the stack and run `docker compose down`. This removes containers but
   preserves the named `postgres_data` volume.
5. Run `docker compose up --build` again and verify the same task once more.

Do not run `docker compose down -v` for this check: `-v` deletes the database
volume and its data.

**Verification record:** Created task 4, `Assignment 3 persistence check`, and
confirmed it remained available after stopping and recreating the app and
PostgreSQL containers with `docker compose down` followed by
`docker compose up --build -d`. The task was retrieved again from
`GET /tasks/4`; the named database volume persisted because `docker compose
down -v` was not used.

## API endpoints

| Method | Path | Purpose | Success |
| --- | --- | --- | --- |
| GET | `/` | Describe the API | 200 |
| GET | `/health` | Health check | 200 |
| GET | `/tasks` | List tasks | 200 |
| GET | `/tasks?done=true&search=milk` | Filter and search tasks | 200 |
| GET | `/tasks/{task_id}` | Get one task | 200 |
| POST | `/tasks` | Create a task | 201 |
| PUT | `/tasks/{task_id}` | Update a task | 200 |
| DELETE | `/tasks/{task_id}` | Delete a task | 204 |
| GET | `/stats` | Show task statistics | 200 |
| POST | `/reset` | Restore example tasks | 200 |

Unknown task IDs return `404`; invalid request bodies return `400`, both with
an `error` field.

## Redis startup check

The app connects to Redis using `REDIS_URL` and pings it during startup. The
Compose configuration waits for Redis's `PING` health check before starting
the app. If Redis is unavailable, the app startup fails rather than silently
reporting a successful check. Redis is used only for this optional connectivity
exercise; task data remains in PostgreSQL.

Check the Redis container and app logs with:

```powershell
docker compose ps
docker compose logs app
```

The Redis service should be healthy and the app should finish startup.

## Index and EXPLAIN ANALYZE

The repository creates a partial index named `idx_tasks_done_true` on task IDs
where `done IS TRUE`. It is useful for queries that select completed tasks.
The benchmark script temporarily seeds 100,000 rows, compares the query plan
before and after creating the index, then rolls back the benchmark rows and
temporary index changes. The permanent index created by the app remains.

Run the benchmark from PowerShell:

```powershell
Get-Content .\docs\index-benchmark.sql -Raw |
  docker compose exec -T db sh -lc 'psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB"'
```

The first `EXPLAIN ANALYZE` should show a sequential scan; the second should
show an index-based scan. The script runs `ANALYZE` before each plan so the
planner has statistics for the seeded rows. Plans and timings depend on the
machine and PostgreSQL version. The script uses a transaction and rolls back
its benchmark data when finished.

Observed in this project with 100,000 additional benchmark rows:

| Before index | After index |
| --- | --- |
| `Seq Scan on tasks` | `Index Only Scan using idx_tasks_done_true` |
| Execution time: 4.198 ms | Execution time: 2.176 ms |

These are one local run's measurements, not guaranteed performance targets.

## Run tests without Docker

The route tests use a small in-memory test double implementing the same
repository interface. This checks that the API contract does not depend on
PostgreSQL. It does **not** replace the real Docker/PostgreSQL persistence
check above.

```powershell
py -3.14 -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements-dev.txt
pytest
```

Use the standard CPython interpreter (not a free-threaded `3.14t` build) for
the local Psycopg binary package. If you have a different standard CPython
version installed, replace `3.14` with that version.
