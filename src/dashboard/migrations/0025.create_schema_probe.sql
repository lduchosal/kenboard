-- Create schema_probe: a migration with no application use, shipped to check
-- that `service kenboard update` (cron, ansible role kenboard) really applies
-- migrations (ken #1268). The 0.5.9 and 0.6.0 auto-updates left 0023 / 0024
-- unapplied and the cause was never found (the migrate output went to a log
-- overwritten every minute). If this table and its row exist after the
-- auto-update to 0.6.2, migrations ran; otherwise
-- /var/log/kenboard_update_history.log says why.
-- The app never reads it; a later 0026.drop_schema_probe removes it.
-- depends: 0024.create_task_usage

-- 1. Create the table if missing.
SET @tbl_exists := (
    SELECT COUNT(*) FROM information_schema.TABLES
    WHERE TABLE_SCHEMA = DATABASE()
      AND TABLE_NAME = 'schema_probe'
);

SET @stmt := IF(
    @tbl_exists = 0,
    'CREATE TABLE schema_probe (
        id          VARCHAR(16)  NOT NULL PRIMARY KEY,
        note        VARCHAR(255) NOT NULL DEFAULT '''',
        applied_at  DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4',
    'DO 0'
);

PREPARE stmt FROM @stmt;
EXECUTE stmt;
DEALLOCATE PREPARE stmt;

-- 2. Record the probe row (no-op when already there).
INSERT IGNORE INTO schema_probe (id, note)
VALUES ('0025', 'kenboard 0.6.2 - auto-update migration check (ken #1268)');

-- rollback
-- forward only: 0026.drop_schema_probe will remove the table.
SELECT 1;
