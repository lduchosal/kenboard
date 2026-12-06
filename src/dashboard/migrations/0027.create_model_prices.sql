-- Create model_prices: the price table applied to task_usage at display time
-- (ken #1261). Prices are never stored with the tokens: a row says "from
-- valid_from on, this (provider, model) costs so much per million tokens",
-- and a usage row is valued at the price in force on the day its session
-- started, so a price change does not rewrite the cost of past tasks.
-- Rows come from `kenboard prices sync` (source 'litellm', BerriAI/litellm's
-- public price map) or are entered by an admin (source 'manual'); a manual
-- row wins, sync never overwrites it. USD per million tokens; NULL = price
-- unknown for that bucket (a usage row with tokens there is left unpriced
-- rather than valued at 0). cache_write_per_mtok is the default 5-minute TTL,
-- cache_write_1h_per_mtok the 1-hour one (task_usage.cache_write_1h_tokens).
-- depends: 0026.add_task_usage_cache_write_1h

-- 1. Create the table if missing.
SET @tbl_exists := (
    SELECT COUNT(*) FROM information_schema.TABLES
    WHERE TABLE_SCHEMA = DATABASE()
      AND TABLE_NAME = 'model_prices'
);

SET @stmt := IF(
    @tbl_exists = 0,
    'CREATE TABLE model_prices (
        id                       INT            AUTO_INCREMENT PRIMARY KEY,
        provider                 VARCHAR(32)    NOT NULL,
        model                    VARCHAR(128)   NOT NULL,
        valid_from               DATE           NOT NULL,
        input_per_mtok           DECIMAL(14,6)  NULL,
        output_per_mtok          DECIMAL(14,6)  NULL,
        cache_read_per_mtok      DECIMAL(14,6)  NULL,
        cache_write_per_mtok     DECIMAL(14,6)  NULL,
        cache_write_1h_per_mtok  DECIMAL(14,6)  NULL,
        source                   VARCHAR(16)    NOT NULL,
        created_by               VARCHAR(100)   NOT NULL DEFAULT '''',
        created_at               DATETIME       NOT NULL DEFAULT CURRENT_TIMESTAMP,
        UNIQUE KEY uq_model_prices (provider, model, valid_from)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4',
    'DO 0'
);

PREPARE stmt FROM @stmt;
EXECUTE stmt;
DEALLOCATE PREPARE stmt;

-- rollback
SELECT 1;
