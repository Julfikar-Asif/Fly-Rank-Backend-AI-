BEGIN;

DROP INDEX IF EXISTS idx_tasks_done_true;

INSERT INTO tasks (title, done)
SELECT 'Index benchmark task ' || series, series % 20 = 0
FROM generate_series(1, 100000) AS generated(series);

ANALYZE tasks;

EXPLAIN (ANALYZE, BUFFERS)
SELECT id FROM tasks WHERE done IS TRUE;

CREATE INDEX idx_tasks_done_true
ON tasks (id)
WHERE done IS TRUE;

ANALYZE tasks;

EXPLAIN (ANALYZE, BUFFERS)
SELECT id FROM tasks WHERE done IS TRUE;

ROLLBACK;
