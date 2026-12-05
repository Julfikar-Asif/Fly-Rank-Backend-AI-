# Assignment 2: SQLite Task API

This project continues Assignment 1 by replacing its in-memory task list with
SQLite. It keeps the same API routes and JSON behavior while saving tasks in a
database file, so data survives server restarts.

## Database

The Python standard-library `sqlite3` module connects the API to SQLite; no
separate database server or SQLite package is needed. On startup, the app
creates `tasks.db` and its `tasks` table next to `main.py` if they do not
already exist. It inserts the three example tasks only when the table is empty.
The generated database file is ignored by Git so a fresh clone creates its own
database automatically.

## Run it

From this directory, create and activate a virtual environment and install the
dependencies:

```powershell
py -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements-dev.txt
```

Start the server:

```powershell
uvicorn main:app --reload
```

Open <http://localhost:8000/docs> for Swagger UI. Run tests from this directory
with:

```powershell
pytest
```

## Endpoints

| Method | Path | Purpose | Success |
| --- | --- | --- | --- |
| GET | `/` | Describe the API | 200 |
| GET | `/health` | Health check | 200 |
| GET | `/tasks` | List tasks | 200 |
| GET | `/tasks?done=true&search=milk` | Filter and search tasks in SQL | 200 |
| GET | `/tasks/{task_id}` | Get one task | 200 |
| POST | `/tasks` | Create a task | 201 |
| PUT | `/tasks/{task_id}` | Update a task | 200 |
| DELETE | `/tasks/{task_id}` | Delete a task | 204 |
| GET | `/stats` | Count tasks using SQL | 200 |
| POST | `/reset` | Restore the three example tasks | 200 |

Invalid request bodies return `400` with an `error` field. An unknown task ID
returns `404` with an `error` field.

## Explore SQLite with DB Browser

Open `tasks.db` in DB Browser for SQLite and choose the `tasks` table under
**Browse Data**. In the **Execute SQL** tab, run queries such as:

```sql
SELECT * FROM tasks;
SELECT * FROM tasks WHERE done = 1;
SELECT COUNT(*) FROM tasks;
UPDATE tasks SET done = 1;
DELETE FROM tasks WHERE done = 1;
```

After running a change query, choose **Write Changes** in DB Browser. Verify a
manual change through the API, for example by requesting
`http://localhost:8000/tasks/1`. Use `POST /reset` from Swagger UI to restore
the three example rows.

## Database viewer screenshot

The screenshot shows the SQL exploration, including an update, and the
resulting task rows:

![SQLite database in DB Browser](./docs/database-viewer.png)

Query shown in the screenshot:

```sql
SELECT * FROM tasks WHERE done = 1;
```

Before the update shown in the screenshot, this query returns task 3,
`Try Swagger UI`. The update marks every task as done, so the final result
shows all three tasks with `done = 1`.

## What changed from Assignment 1

The API still exposes the same routes, validations, and status codes. Each
request now reads or writes rows with SQL instead of modifying a Python list.
SQLite stores `done` as `0` or `1`, which the API returns as JSON `false` or
`true`. The tasks survive application restarts because the database is stored
on disk.
