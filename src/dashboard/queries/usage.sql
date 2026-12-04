-- LLM token usage per task (ken #1261). Rows are pushed by harness
-- collectors (``ken usage push``) through ``PUT /api/v1/tasks/<id>/usage``.
-- Each row holds the cumulative counters of one (harness, session, model)
-- for one task, so a push replaces the row instead of adding to it.

-- name: usage_upsert!
-- Insert or replace the counters of one (task, harness, session, model).
-- ``updated_at`` is bumped by ``ON UPDATE CURRENT_TIMESTAMP`` only when a
-- value actually changes, so a no-op re-push keeps the original timestamp.
INSERT INTO task_usage (
    task_id, harness, harness_version, session_id, provider, model, calls,
    input_tokens, output_tokens, reasoning_tokens,
    cache_read_tokens, cache_write_tokens,
    started_at, ended_at, raw, reported_by
)
VALUES (
    :task_id, :harness, :harness_version, :session_id, :provider, :model, :calls,
    :input_tokens, :output_tokens, :reasoning_tokens,
    :cache_read_tokens, :cache_write_tokens,
    :started_at, :ended_at, :raw, :reported_by
)
ON DUPLICATE KEY UPDATE
    harness_version = VALUES(harness_version),
    provider = VALUES(provider),
    calls = VALUES(calls),
    input_tokens = VALUES(input_tokens),
    output_tokens = VALUES(output_tokens),
    reasoning_tokens = VALUES(reasoning_tokens),
    cache_read_tokens = VALUES(cache_read_tokens),
    cache_write_tokens = VALUES(cache_write_tokens),
    started_at = VALUES(started_at),
    ended_at = VALUES(ended_at),
    raw = VALUES(raw),
    reported_by = VALUES(reported_by);


-- name: usage_get_for_task
-- Every usage row of a task, oldest session first. ``raw`` is left out:
-- it is an audit copy for re-normalisation, not something to display.
SELECT task_id, harness, harness_version, session_id, provider, model, calls,
       input_tokens, output_tokens, reasoning_tokens,
       cache_read_tokens, cache_write_tokens,
       started_at, ended_at, reported_by, updated_at
FROM task_usage
WHERE task_id = :task_id
ORDER BY started_at IS NULL ASC, started_at ASC, harness ASC, session_id ASC, model ASC;
