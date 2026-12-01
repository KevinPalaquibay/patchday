-- =====================================================================
-- PatchDay — APP database (the Apex-themed services being deployed)
-- MySQL 8.0.16+ (uses CHECK constraints, JSON, window functions in views)
-- Owned by: profiles, leaderboard, matchmaking, apex-ingest
--
-- No CREATE DATABASE / USE here: tools/migrate.py creates one app database
-- per environment (patchday_app_staging, patchday_app_prod, patchday_app_dev)
-- and runs this file inside it.
-- =====================================================================

-- ---------------------------------------------------------------------
-- Players you track (you, friends, pros). The ingest worker polls these.
-- ---------------------------------------------------------------------
CREATE TABLE players (
  id              BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
  platform        ENUM('PC','PS4','X1','SWITCH') NOT NULL,
  uid             VARCHAR(32)  NULL,                  -- resolved by apex-ingest on first poll
  player_name     VARCHAR(64)  NOT NULL,
  is_pro          BOOLEAN      NOT NULL DEFAULT FALSE,
  is_active       BOOLEAN      NOT NULL DEFAULT TRUE, -- stop polling without deleting history
  poll_interval_s INT UNSIGNED NOT NULL DEFAULT 600,
  last_polled_at  DATETIME(3)  NULL,
  created_at      DATETIME(3)  NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
  updated_at      DATETIME(3)  NOT NULL DEFAULT CURRENT_TIMESTAMP(3) ON UPDATE CURRENT_TIMESTAMP(3),
  UNIQUE KEY uq_players_platform_uid (platform, uid),     -- MySQL allows many NULLs here
  UNIQUE KEY uq_players_platform_name (platform, player_name),
  KEY ix_players_due_for_poll (is_active, last_polled_at)   -- "who should I poll next?"
) ENGINE=InnoDB;

-- ---------------------------------------------------------------------
-- One row per /bridge poll. Append-only: history is what makes
-- "+340 RP this week" possible.
-- ---------------------------------------------------------------------
CREATE TABLE player_stat_snapshots (
  id              BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
  player_id       BIGINT UNSIGNED NOT NULL,
  captured_at     DATETIME(3)  NOT NULL,
  source          ENUM('als','trn','mock') NOT NULL,  -- Apex Legends Status, Tracker Network, or local mock
  account_level   INT UNSIGNED NULL,
  rank_name       VARCHAR(32)  NULL,                  -- e.g. 'Diamond'
  rank_division   TINYINT UNSIGNED NULL,
  rank_score      INT UNSIGNED NULL,                  -- RP
  total_kills     BIGINT UNSIGNED NULL,
  total_damage    BIGINT UNSIGNED NULL,
  total_wins      INT UNSIGNED NULL,
  selected_legend VARCHAR(32)  NULL,
  is_online       BOOLEAN      NULL,
  raw_payload     JSON         NULL,                  -- keep the original so you can re-parse after upstream schema changes
  CONSTRAINT fk_snap_player FOREIGN KEY (player_id) REFERENCES players(id),
  KEY ix_snap_player_time (player_id, captured_at),   -- latest-per-player + history charts
  KEY ix_snap_time (captured_at)                      -- retention cleanup
  -- NOTE: the "slow leaderboard" bad release ships a query that ignores
  -- ix_snap_player_time (e.g. wraps captured_at in a function). Leave this
  -- index alone and break the query instead.
) ENGINE=InnoDB;

-- Per-legend tracker values from the same snapshot (kills as Wraith, etc.)
CREATE TABLE legend_stat_snapshots (
  id            BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
  snapshot_id   BIGINT UNSIGNED NOT NULL,
  legend_name   VARCHAR(32)  NOT NULL,
  stat_key      VARCHAR(64)  NOT NULL,               -- e.g. 'kills', 'damage', 'wins_season_x'
  stat_value    BIGINT       NOT NULL,
  CONSTRAINT fk_legend_snap FOREIGN KEY (snapshot_id) REFERENCES player_stat_snapshots(id) ON DELETE CASCADE,
  UNIQUE KEY uq_legend_snap (snapshot_id, legend_name, stat_key),
  KEY ix_legend_board (legend_name, stat_key, stat_value)
) ENGINE=InnoDB;

-- ---------------------------------------------------------------------
-- Leaderboard: materialized by a job so reads are a single indexed scan.
-- board_key examples: 'rp', 'kills', 'damage', 'legend:Wraith:kills'
-- period examples:    'all_time', '2026-W48', 'split-2'
-- ---------------------------------------------------------------------
CREATE TABLE leaderboard_entries (
  board_key     VARCHAR(96)  NOT NULL,
  period        VARCHAR(32)  NOT NULL,
  player_id     BIGINT UNSIGNED NOT NULL,
  position      INT UNSIGNED NOT NULL,
  value         BIGINT       NOT NULL,
  delta_value   BIGINT       NULL,                    -- gain during the period
  computed_at   DATETIME(3)  NOT NULL,
  PRIMARY KEY (board_key, period, player_id),
  KEY ix_board_rank (board_key, period, position),
  CONSTRAINT fk_lb_player FOREIGN KEY (player_id) REFERENCES players(id)
) ENGINE=InnoDB;

-- ---------------------------------------------------------------------
-- /predator history: RP needed for Apex Predator over a split
-- ---------------------------------------------------------------------
CREATE TABLE predator_thresholds (
  id             BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
  captured_at    DATETIME(3) NOT NULL,
  platform       ENUM('PC','PS4','X1','SWITCH') NOT NULL,
  ranked_mode    ENUM('RP','AP') NOT NULL DEFAULT 'RP',
  points_needed  INT UNSIGNED NOT NULL,
  masters_count  INT UNSIGNED NULL,
  KEY ix_pred_platform_time (platform, ranked_mode, captured_at)
) ENGINE=InnoDB;

-- ---------------------------------------------------------------------
-- /maprotation history (a map change is the fake "patch event" that
-- triggers a traffic spike in the load generator)
-- ---------------------------------------------------------------------
CREATE TABLE map_rotations (
  id              BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
  captured_at     DATETIME(3) NOT NULL,
  game_mode       VARCHAR(32) NOT NULL,              -- 'battle_royale', 'ranked', 'ltm'
  current_map     VARCHAR(64) NOT NULL,
  current_ends_at DATETIME(3) NULL,
  next_map        VARCHAR(64) NULL,
  next_starts_at  DATETIME(3) NULL,
  KEY ix_maprot_mode_time (game_mode, captured_at)
) ENGINE=InnoDB;

-- /servers history for the status page
CREATE TABLE server_status_checks (
  id           BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
  captured_at  DATETIME(3) NOT NULL,
  service_name VARCHAR(64) NOT NULL,                 -- e.g. 'EA_accounts', 'Crossplay'
  region       VARCHAR(32) NOT NULL,
  status       ENUM('UP','SLOW','DOWN','UNKNOWN') NOT NULL,
  response_ms  INT UNSIGNED NULL,
  KEY ix_status_svc_time (service_name, region, captured_at)
) ENGINE=InnoDB;

-- ---------------------------------------------------------------------
-- Ingest bookkeeping. Exported as Prometheus metrics too, but storing
-- runs lets you show "429s per run" before/after a bad release.
-- ---------------------------------------------------------------------
CREATE TABLE ingest_runs (
  id              BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
  job_name        VARCHAR(64) NOT NULL,              -- 'players', 'predator', 'maprotation', 'servers'
  app_version     VARCHAR(64) NOT NULL,              -- image tag that ran it -> ties failures to a release
  started_at      DATETIME(3) NOT NULL,
  finished_at     DATETIME(3) NULL,
  status          ENUM('running','succeeded','partial','failed') NOT NULL,
  requests_made   INT UNSIGNED NOT NULL DEFAULT 0,
  http_429_count  INT UNSIGNED NOT NULL DEFAULT 0,
  parse_errors    INT UNSIGNED NOT NULL DEFAULT 0,
  rows_written    INT UNSIGNED NOT NULL DEFAULT 0,
  error_message   TEXT NULL,
  KEY ix_ingest_job_time (job_name, started_at)
) ENGINE=InnoDB;

-- ---------------------------------------------------------------------
-- Simulated matchmaking, using real RP from tracked players
-- ---------------------------------------------------------------------
CREATE TABLE lobbies (
  id          BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
  region      VARCHAR(16) NOT NULL,
  game_mode   VARCHAR(32) NOT NULL,
  avg_rp      INT UNSIGNED NULL,
  rp_spread   INT UNSIGNED NULL,                     -- max-min RP: a matchmaking-quality metric
  created_at  DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3)
) ENGINE=InnoDB;

CREATE TABLE queue_tickets (
  id             BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
  player_id      BIGINT UNSIGNED NOT NULL,
  region         VARCHAR(16) NOT NULL,
  game_mode      VARCHAR(32) NOT NULL,
  rp_at_enqueue  INT UNSIGNED NOT NULL,
  -- Version of the pod that accepted the ticket. Workers only match tickets of
  -- their own version, so a canary's matching bugs only hit canary traffic and
  -- show up under the canary's version label.
  handled_by_version VARCHAR(64) NOT NULL,
  status         ENUM('waiting','matched','cancelled','timed_out') NOT NULL DEFAULT 'waiting',
  lobby_id       BIGINT UNSIGNED NULL,
  enqueued_at    DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
  resolved_at    DATETIME(3) NULL,
  CONSTRAINT fk_ticket_player FOREIGN KEY (player_id) REFERENCES players(id),
  CONSTRAINT fk_ticket_lobby  FOREIGN KEY (lobby_id)  REFERENCES lobbies(id),
  -- Matcher scans waiting tickets per region/mode, oldest first.
  -- Workers claim batches with SELECT ... FOR UPDATE SKIP LOCKED.
  KEY ix_ticket_queue (status, handled_by_version, region, game_mode, enqueued_at),
  KEY ix_ticket_timeout (status, enqueued_at),
  KEY ix_ticket_player (player_id, status)
) ENGINE=InnoDB;

-- ---------------------------------------------------------------------
-- Convenience view: latest snapshot per player (MySQL 8 window function)
-- ---------------------------------------------------------------------
CREATE OR REPLACE VIEW v_latest_player_stats AS
SELECT *
FROM (
  SELECT s.*,
         ROW_NUMBER() OVER (PARTITION BY s.player_id ORDER BY s.captured_at DESC) AS rn
  FROM player_stat_snapshots s
) ranked
WHERE rn = 1;
