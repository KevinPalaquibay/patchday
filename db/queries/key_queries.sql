-- =====================================================================
-- The queries that matter most. Each one maps to a use case / interview story.
-- Parameters use :name style (SQLAlchemy text() bind params). Run against the
-- platform DB (patchday_platform) or an app DB (patchday_app_<env>) as noted.
-- =====================================================================

-- ---------------------------------------------------------------------
-- 1. Acquire the deploy lease (use case: two deploys at once)
--    Inserts a lock, or takes over one that has EXPIRED. Never steals a live one.
--    Check affected rows: 1 = new lock, 2 = took over expired lock, 0 = someone holds it.
--    (Make sure your driver is NOT using CLIENT_FOUND_ROWS, or "held" also reports 1.
--     Safest: re-SELECT the row and compare deployment_id to yours.)
-- ---------------------------------------------------------------------
INSERT INTO deploy_locks
  (service_id, environment_id, deployment_id, holder, acquired_at, expires_at)
VALUES
  (:service_id, :environment_id, :deployment_id, :holder, NOW(3), NOW(3) + INTERVAL 60 SECOND)
ON DUPLICATE KEY UPDATE
  deployment_id = IF(expires_at < NOW(3), VALUES(deployment_id), deployment_id),
  holder        = IF(expires_at < NOW(3), VALUES(holder),        holder),
  acquired_at   = IF(expires_at < NOW(3), VALUES(acquired_at),   acquired_at),
  expires_at    = IF(expires_at < NOW(3), VALUES(expires_at),    expires_at);
-- NOTE: MySQL evaluates these assignments left to right, and expires_at is
-- updated LAST on purpose so the earlier IF()s still see the old value.
-- (VALUES() is deprecated in 8.0.20+; the row-alias form `AS new` works too.)

-- Renew the lease on every heartbeat (only if you still own it)
UPDATE deploy_locks
SET expires_at = NOW(3) + INTERVAL 60 SECOND
WHERE service_id = :service_id AND environment_id = :environment_id
  AND holder = :holder AND deployment_id = :deployment_id;

-- ---------------------------------------------------------------------
-- 2. State transition with optimistic locking
--    Prevents two controller replicas from both advancing the same rollout.
--    0 rows affected = someone else changed it first -> re-read and retry/abort.
-- ---------------------------------------------------------------------
UPDATE deployments
SET status = :new_status,
    current_step = :step,
    current_weight = :weight,
    row_version = row_version + 1,
    heartbeat_at = NOW(3)
WHERE id = :deployment_id
  AND row_version = :expected_row_version;

-- ---------------------------------------------------------------------
-- 3. Find orphaned rollouts (use case: platform crashes mid-rollout)
--    Run on controller startup and every 30s.
-- ---------------------------------------------------------------------
SELECT id, status, current_step, current_weight, controller_id
FROM deployments
WHERE status IN ('in_progress','rolling_back','paused')
  AND heartbeat_at < NOW(3) - INTERVAL 90 SECOND
FOR UPDATE SKIP LOCKED;

-- ---------------------------------------------------------------------
-- 4. Is this environment frozen right now? (use case: deploy freezes)
-- ---------------------------------------------------------------------
SELECT id, name, reason, allow_hotfix
FROM freeze_windows
WHERE environment_id = :environment_id
  AND (service_id IS NULL OR service_id = :service_id)
  AND NOW(3) BETWEEN starts_at AND ends_at;

-- ---------------------------------------------------------------------
-- 5. Rebuild the weekly RP leaderboard (apex-ingest job, after each poll cycle)
--    value = latest RP this week; delta = latest - first RP this week
-- ---------------------------------------------------------------------
REPLACE INTO leaderboard_entries
  (board_key, period, player_id, position, value, delta_value, computed_at)
SELECT
  'rp', :period_label, player_id,
  RANK() OVER (ORDER BY last_rp DESC),
  last_rp, last_rp - first_rp, NOW(3)
FROM (
  SELECT DISTINCT
    player_id,
    FIRST_VALUE(CAST(rank_score AS SIGNED)) OVER w_asc  AS first_rp,
    FIRST_VALUE(CAST(rank_score AS SIGNED)) OVER w_desc AS last_rp
  FROM player_stat_snapshots
  WHERE captured_at >= :period_start AND captured_at < :period_end   -- sargable: uses ix_snap_player_time
    AND rank_score IS NOT NULL
  WINDOW w_asc  AS (PARTITION BY player_id ORDER BY captured_at ASC),
         w_desc AS (PARTITION BY player_id ORDER BY captured_at DESC)
) per_player;
-- BAD RELEASE "slow-leaderboard": change the WHERE to
--   WHERE YEARWEEK(captured_at) = YEARWEEK(NOW())
-- Wrapping the column in a function prevents index use -> full scan -> p99 spikes.
-- Run EXPLAIN on both versions and screenshot it for your README.

-- Read path (what the leaderboard service serves): a single indexed range scan
SELECT e.position, p.player_name, p.platform, e.value, e.delta_value
FROM leaderboard_entries e
JOIN players p ON p.id = e.player_id
WHERE e.board_key = 'rp' AND e.period = :period_label
ORDER BY e.position
LIMIT 50;

-- ---------------------------------------------------------------------
-- 6. Matchmaking worker claims a batch of waiting tickets
--    SKIP LOCKED lets N worker pods pull from the same queue without
--    double-matching anyone. Run inside a transaction.
-- ---------------------------------------------------------------------
SELECT id, player_id, rp_at_enqueue
FROM queue_tickets
WHERE status = 'waiting' AND handled_by_version = :my_version
  AND region = :region AND game_mode = :mode
ORDER BY enqueued_at
LIMIT 60
FOR UPDATE SKIP LOCKED;
-- ...group into lobbies of 60 by RP band, INSERT lobbies, then:
-- UPDATE queue_tickets SET status='matched', lobby_id=:lobby, resolved_at=NOW(3) WHERE id IN (...);

-- Time out stale tickets (BAD RELEASE "matchmaking-timeout" makes this spike)
UPDATE queue_tickets
SET status = 'timed_out', resolved_at = NOW(3)
WHERE status = 'waiting' AND enqueued_at < NOW(3) - INTERVAL 120 SECOND;

-- ---------------------------------------------------------------------
-- 7. Which players are due for polling? (respects the 5 req/s API budget)
-- ---------------------------------------------------------------------
SELECT id, platform, uid
FROM players
WHERE is_active = TRUE
  AND (last_polled_at IS NULL
       OR last_polled_at < NOW(3) - INTERVAL poll_interval_s SECOND)
ORDER BY last_polled_at IS NOT NULL, last_polled_at   -- never-polled first
LIMIT :batch_size;

-- ---------------------------------------------------------------------
-- 8. Evidence for the AI explainer: everything about one failed rollout
-- ---------------------------------------------------------------------
SELECT s.step_name, s.target_weight, c.metric_name, c.comparator, c.threshold,
       r.observed_value, r.baseline_value, r.passed, r.evaluated_at
FROM deployment_steps s
JOIN analysis_results r ON r.deployment_step_id = s.id
JOIN analysis_checks  c ON c.id = r.check_id
WHERE s.deployment_id = :deployment_id
ORDER BY r.evaluated_at;
