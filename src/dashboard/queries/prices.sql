-- Model price table (ken #1261), applied to task_usage at display time by
-- dashboard.pricing. USD per million tokens; NULL = unknown for that bucket.

-- name: price_get_all
-- Every price row, history included: small (a row per model and price
-- change), loaded whole by the pages that value usage.
SELECT id, provider, model, valid_from,
       input_per_mtok, output_per_mtok, cache_read_per_mtok,
       cache_write_per_mtok, cache_write_1h_per_mtok,
       source, created_by, created_at
FROM model_prices
ORDER BY provider ASC, model ASC, valid_from ASC;


-- name: price_get_by_id^
SELECT id, provider, model, valid_from, source
FROM model_prices
WHERE id = :id;


-- name: price_upsert!
-- Insert a price row, or replace the one of the same (provider, model,
-- valid_from): a second sync the same day, or an admin correcting a row.
INSERT INTO model_prices (
    provider, model, valid_from,
    input_per_mtok, output_per_mtok, cache_read_per_mtok,
    cache_write_per_mtok, cache_write_1h_per_mtok,
    source, created_by
)
VALUES (
    :provider, :model, :valid_from,
    :input_per_mtok, :output_per_mtok, :cache_read_per_mtok,
    :cache_write_per_mtok, :cache_write_1h_per_mtok,
    :source, :created_by
)
ON DUPLICATE KEY UPDATE
    input_per_mtok = VALUES(input_per_mtok),
    output_per_mtok = VALUES(output_per_mtok),
    cache_read_per_mtok = VALUES(cache_read_per_mtok),
    cache_write_per_mtok = VALUES(cache_write_per_mtok),
    cache_write_1h_per_mtok = VALUES(cache_write_1h_per_mtok),
    source = VALUES(source),
    created_by = VALUES(created_by);


-- name: price_delete!
DELETE FROM model_prices WHERE id = :id;
