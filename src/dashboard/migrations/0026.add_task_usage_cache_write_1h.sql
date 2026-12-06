-- Add task_usage.cache_write_1h_tokens (ken #1261): the part of
-- cache_write_tokens written with a 1-hour TTL. Anthropic bills a 1-hour
-- cache write at 2x the input price against 1.25x for the default 5 minutes,
-- and Claude Code writes its cache with the 1-hour TTL: without the split
-- the cost shown on the card would be off by 60 % on that bucket. Same
-- convention as reasoning_tokens ⊂ output_tokens: a subset, so
-- cache_write_tokens keeps meaning "every cached write" and older collectors
-- (field absent, 0) stay valid.
-- depends: 0025.create_schema_probe

-- 1. Add the column if missing.
SET @col_exists := (
    SELECT COUNT(*) FROM information_schema.COLUMNS
    WHERE TABLE_SCHEMA = DATABASE()
      AND TABLE_NAME = 'task_usage'
      AND COLUMN_NAME = 'cache_write_1h_tokens'
);

SET @stmt := IF(
    @col_exists = 0,
    'ALTER TABLE task_usage ADD COLUMN cache_write_1h_tokens BIGINT UNSIGNED NOT NULL DEFAULT 0 AFTER cache_write_tokens',
    'DO 0'
);

PREPARE stmt FROM @stmt;
EXECUTE stmt;
DEALLOCATE PREPARE stmt;

-- rollback
SELECT 1;
