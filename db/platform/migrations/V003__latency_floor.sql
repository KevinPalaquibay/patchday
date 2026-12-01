-- Ratio checks get an absolute floor: below it, a "2x slower" canary still passes.
-- Found in the first end-to-end run: 11 ms vs 5 ms p99 (2.2x) triggered a rollback.
ALTER TABLE analysis_checks
  ADD COLUMN min_observed DECIMAL(18,6) NULL
  COMMENT 'ratio checks: observed values at or below this always pass';

UPDATE analysis_checks SET min_observed = 0.100 WHERE metric_name = 'p99_latency_ratio';   -- 100 ms
