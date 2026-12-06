from collections.abc import Sequence
import os
from typing import Protocol

import psycopg
from psycopg.rows import dict_row

from models import Task, TaskStats


class TaskRepository(Protocol):
    def initialize(self) -> None: ...

    def list_tasks(self, done: bool | None, search: str | None) -> list[Task]: ...

    def get_task(self, task_id: int) -> Task | None: ...

    def create_task(self, title: str) -> Task: ...

    def update_task(
        self,
        task_id: int,
        title: str | None,
        done: bool | None,
    ) -> Task | None: ...

    def delete_task(self, task_id: int) -> bool: ...

    def get_stats(self) -> TaskStats: ...

    def reset_tasks(self) -> list[Task]: ...


class PostgresTaskRepository:
    def __init__(self, database_url: str) -> None:
        if not database_url:
            raise ValueError("DATABASE_URL must be set")
        self._database_url = database_url

    def _connect(self) -> psycopg.Connection[dict[str, object]]:
        return psycopg.connect(self._database_url, row_factory=dict_row)

    @staticmethod
    def _to_task(row: dict[str, object]) -> Task:
        return Task(
            id=int(row["id"]),
            title=str(row["title"]),
            done=bool(row["done"]),
        )

    def initialize(self) -> None:
        with self._connect() as connection:
            connection.execute("SELECT 1")
            connection.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_tasks_done_true
                ON tasks (id)
                WHERE done IS TRUE
                """
            )

    def list_tasks(self, done: bool | None, search: str | None) -> list[Task]:
        conditions: list[str] = []
        parameters: list[object] = []

        if done is not None:
            conditions.append("done = %s")
            parameters.append(done)

        search_term = search.strip() if search else ""
        if search_term:
            escaped_term = (
                search_term.replace("\\", "\\\\")
                .replace("%", "\\%")
                .replace("_", "\\_")
            )
            conditions.append("title ILIKE %s ESCAPE E'\\\\'")
            parameters.append(f"%{escaped_term}%")

        query = "SELECT id, title, done FROM tasks"
        if conditions:
            query += " WHERE " + " AND ".join(conditions)
        query += " ORDER BY id"

        with self._connect() as connection:
            rows = connection.execute(query, parameters).fetchall()
        return [self._to_task(row) for row in rows]

    def get_task(self, task_id: int) -> Task | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT id, title, done FROM tasks WHERE id = %s",
                (task_id,),
            ).fetchone()
        return self._to_task(row) if row is not None else None

    def create_task(self, title: str) -> Task:
        with self._connect() as connection:
            row = connection.execute(
                """
                INSERT INTO tasks (title, done)
                VALUES (%s, FALSE)
                RETURNING id, title, done
                """,
                (title,),
            ).fetchone()
        if row is None:
            raise RuntimeError("PostgreSQL did not return the created task")
        return self._to_task(row)

    def update_task(
        self,
        task_id: int,
        title: str | None,
        done: bool | None,
    ) -> Task | None:
        with self._connect() as connection:
            row = connection.execute(
                """
                UPDATE tasks
                SET title = COALESCE(%s, title),
                    done = COALESCE(%s, done)
                WHERE id = %s
                RETURNING id, title, done
                """,
                (title, done, task_id),
            ).fetchone()
        return self._to_task(row) if row is not None else None

    def delete_task(self, task_id: int) -> bool:
        with self._connect() as connection:
            row = connection.execute(
                "DELETE FROM tasks WHERE id = %s RETURNING id",
                (task_id,),
            ).fetchone()
        return row is not None

    def get_stats(self) -> TaskStats:
        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT COUNT(*) AS total,
                       COUNT(*) FILTER (WHERE done) AS done
                FROM tasks
                """
            ).fetchone()
        if row is None:
            raise RuntimeError("PostgreSQL did not return task statistics")
        total = int(row["total"])
        completed = int(row["done"])
        return TaskStats(total=total, done=completed, open=total - completed)

    def reset_tasks(self) -> list[Task]:
        with self._connect() as connection:
            connection.execute("TRUNCATE TABLE tasks RESTART IDENTITY")
            rows: Sequence[dict[str, object]] = connection.execute(
                """
                INSERT INTO tasks (title, done)
                VALUES
                    ('Learn Python', FALSE),
                    ('Build an API', FALSE),
                    ('Try Swagger UI', TRUE)
                RETURNING id, title, done
                """
            ).fetchall()
        return [
            self._to_task(row)
            for row in sorted(rows, key=lambda task_row: int(task_row["id"]))
        ]


def create_repository() -> TaskRepository:
    database_url = os.environ.get("DATABASE_URL")
    if not database_url:
        raise RuntimeError(
            "DATABASE_URL is not set. Copy .env.example to .env and start with Docker Compose."
        )
    return PostgresTaskRepository(database_url)
