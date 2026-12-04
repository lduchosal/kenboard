-- Create task_usage: LLM token consumption attributed to a task (ken #1261).
-- One row per (task, harness, session, model). A harness pushes the
-- *cumulative* counters of a session, so the row is upserted, never added
-- to: re-pushing the same session is idempotent. Counters are raw tokens
-- in disjoint buckets (input excludes cached input, reasoning is a subset
-- of output) — prices are applied at display time, never stored. The
-- server is harness-agnostic: the collector of each harness normalises its
-- own usage format before pushing (doc/llm-usage.md).
-- The UNIQUE key leads with task_id, so it also serves the foreign key.
-- depends: 0023.create_rate_limit_hits

-- 1. Create the table if missing.
SET @tbl_exists := (
    SELECT COUNT(*) FROM information_schema.TABLES
    WHERE TABLE_SCHEMA = DATABASE()
      AND TABLE_NAME = 'task_usage'
);

SET @stmt := IF(
    @tbl_exists = 0,
    'CREATE TABLE task_usage (
        id                  INT             AUTO_INCREMENT PRIMARY KEY,
        task_id             INT             NOT NULL,
        harness             VARCHAR(64)     NOT NULL,
        harness_version     VARCHAR(64)     NOT NULL DEFAULT '''',
        session_id          VARCHAR(128)    NOT NULL,
        provider            VARCHAR(32)     NOT NULL DEFAULT '''',
        model               VARCHAR(128)    NOT NULL,
        calls               INT UNSIGNED    NOT NULL DEFAULT 0,
        input_tokens        BIGINT UNSIGNED NOT NULL DEFAULT 0,
        output_tokens       BIGINT UNSIGNED NOT NULL DEFAULT 0,
        reasoning_tokens    BIGINT UNSIGNED NOT NULL DEFAULT 0,
        cache_read_tokens   BIGINT UNSIGNED NOT NULL DEFAULT 0,
        cache_write_tokens  BIGINT UNSIGNED NOT NULL DEFAULT 0,
        started_at          DATETIME        NULL,
        ended_at            DATETIME        NULL,
        raw                 TEXT            NULL,
        reported_by         VARCHAR(100)    NOT NULL DEFAULT '''',
        updated_at          DATETIME        NOT NULL DEFAULT CURRENT_TIMESTAMP
                                            ON UPDATE CURRENT_TIMESTAMP,
        UNIQUE KEY uq_task_usage (task_id, harness, session_id, model),
        FOREIGN KEY (task_id) REFERENCES tasks(id) ON DELETE CASCADE
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4',
    'DO 0'
);

PREPARE stmt FROM @stmt;
EXECUTE stmt;
DEALLOCATE PREPARE stmt;

-- rollback
SELECT 1;
