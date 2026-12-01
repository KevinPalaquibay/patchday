-- =====================================================================
-- PatchDay — PLATFORM database (the deploy service / rollout engine)
-- MySQL 8.0.16+
-- Kept in a SEPARATE database from the app on purpose: a bad app release
-- (e.g. a runaway query) must never take down the system that rolls it back.
-- =====================================================================

-- tools/migrate.py creates the database and runs this file inside it.

-- ---------------------------------------------------------------------
-- What can be deployed, and where
-- ---------------------------------------------------------------------
CREATE TABLE services (
  id           INT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
  name         VARCHAR(64)  NOT NULL,                -- registered from an app's service.yaml (pdctl service register)
  repo         VARCHAR(255) NOT NULL,
  helm_chart   VARCHAR(255) NOT NULL,                -- chart used to install it
  owner_team   VARCHAR(64)  NOT NULL,                -- the app it belongs to, e.g. 'apex-tracker'
  created_at   DATETIME(3)  NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
  UNIQUE KEY uq_services_name (name)
) ENGINE=InnoDB;

CREATE TABLE environments (
  id                 INT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
  name               VARCHAR(32)  NOT NULL,          -- 'dev', 'staging', 'prod'
  kube_context       VARCHAR(128) NOT NULL,
  kube_namespace     VARCHAR(64)  NOT NULL,
  requires_approval  BOOLEAN      NOT NULL DEFAULT FALSE,
  UNIQUE KEY uq_env_name (name)
) ENGINE=InnoDB;

-- Rollout plan per service+environment. Step names are the hobby flavor.
-- steps_json example:
-- [{"name":"drop-in","weight":10,"hold_s":120},
--  {"name":"mid-game","weight":50,"hold_s":300,"approval":true},
--  {"name":"champion","weight":100,"hold_s":0}]
CREATE TABLE rollout_policies (
  id              INT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
  service_id      INT UNSIGNED NOT NULL,
  environment_id  INT UNSIGNED NOT NULL,
  strategy        ENUM('canary','rolling','blue_green') NOT NULL DEFAULT 'canary',
  steps_json      JSON NOT NULL,
  updated_at      DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3) ON UPDATE CURRENT_TIMESTAMP(3),
  UNIQUE KEY uq_policy (service_id, environment_id),
  CONSTRAINT fk_policy_service FOREIGN KEY (service_id) REFERENCES services(id),
  CONSTRAINT fk_policy_env     FOREIGN KEY (environment_id) REFERENCES environments(id)
) ENGINE=InnoDB;

-- Health checks evaluated at each step (PromQL lives here, not in code)
CREATE TABLE analysis_checks (
  id              INT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
  policy_id       INT UNSIGNED NOT NULL,
  metric_name     VARCHAR(64)  NOT NULL,             -- 'error_rate', 'p99_latency_ms', 'pod_restarts', 'outbound_429_rate', 'parse_errors'
  promql          TEXT         NOT NULL,             -- query with {{version}} placeholder for canary vs stable
  comparator      ENUM('lt','lte','gt','gte') NOT NULL,
  threshold       DECIMAL(18,6) NOT NULL,
  compare_to_baseline BOOLEAN  NOT NULL DEFAULT FALSE, -- true = threshold is a ratio vs stable version
  failure_limit   TINYINT UNSIGNED NOT NULL DEFAULT 1, -- consecutive failures before rollback
  min_observed    DECIMAL(18,6) NULL,                -- ratio checks: values at or below this always pass (e.g. 0.1 s p99)
  enabled         BOOLEAN NOT NULL DEFAULT TRUE,     -- re-registering a service without a check disables it (history keeps its FK)
  CONSTRAINT fk_check_policy FOREIGN KEY (policy_id) REFERENCES rollout_policies(id) ON DELETE CASCADE,
  UNIQUE KEY uq_check_metric (policy_id, metric_name)
) ENGINE=InnoDB;

-- ---------------------------------------------------------------------
-- Releases (immutable build artifacts) and deployments (attempts to ship them)
-- ---------------------------------------------------------------------
CREATE TABLE releases (
  id            BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
  service_id    INT UNSIGNED NOT NULL,
  version       VARCHAR(64)  NOT NULL,               -- image tag, e.g. git short SHA
  image         VARCHAR(255) NOT NULL,               -- e.g. patchday/profiles:3f9c2ab (tag = git SHA, never 'latest')
  image_digest  VARCHAR(80)  NULL,                   -- sha256:... from a registry (CI) or image ID (local kind)
  commit_sha    CHAR(40)     NOT NULL,
  pr_number     INT UNSIGNED NULL,
  author        VARCHAR(64)  NOT NULL,
  created_at    DATETIME(3)  NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
  UNIQUE KEY uq_release (service_id, version),
  CONSTRAINT fk_release_service FOREIGN KEY (service_id) REFERENCES services(id)
) ENGINE=InnoDB;

CREATE TABLE deployments (
  id                   BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
  release_id           BIGINT UNSIGNED NOT NULL,
  environment_id       INT UNSIGNED    NOT NULL,
  previous_release_id  BIGINT UNSIGNED NULL,         -- last succeeded release, if PatchDay deployed it
  previous_image       VARCHAR(255) NULL,            -- image running in stable when we started (rollback target for rolling updates)
  baseline_version     VARCHAR(64)  NULL,            -- stable's version label, used for canary-vs-baseline checks
  status ENUM('queued','in_progress','paused','awaiting_approval',
              'succeeded','rolling_back','rolled_back','failed','cancelled') NOT NULL DEFAULT 'queued',
  current_step         TINYINT UNSIGNED NOT NULL DEFAULT 0,
  current_weight       TINYINT UNSIGNED NOT NULL DEFAULT 0,
  trigger_source       ENUM('github_actions','cli','api','mcp') NOT NULL,
  triggered_by         VARCHAR(64) NOT NULL,
  is_hotfix            BOOLEAN     NOT NULL DEFAULT FALSE,
  plan_json            JSON        NOT NULL,          -- steps copied from rollout_policies at creation: editing a policy never changes a rollout in flight
  rollback_reason      TEXT        NULL,
  -- crash recovery: the controller that owns this rollout heartbeats here.
  -- If heartbeat_at goes stale, another replica adopts the rollout.
  controller_id        VARCHAR(64) NULL,
  heartbeat_at         DATETIME(3) NULL,
  row_version          INT UNSIGNED NOT NULL DEFAULT 0, -- optimistic locking for state transitions
  created_at           DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
  started_at           DATETIME(3) NULL,
  finished_at          DATETIME(3) NULL,
  CONSTRAINT fk_dep_release  FOREIGN KEY (release_id)          REFERENCES releases(id),
  CONSTRAINT fk_dep_prev     FOREIGN KEY (previous_release_id) REFERENCES releases(id),
  CONSTRAINT fk_dep_env      FOREIGN KEY (environment_id)      REFERENCES environments(id),
  CONSTRAINT ck_dep_weight   CHECK (current_weight <= 100),
  KEY ix_dep_env_status (environment_id, status),
  KEY ix_dep_heartbeat (status, heartbeat_at),       -- "find orphaned rollouts"
  KEY ix_dep_finished (environment_id, finished_at)  -- DORA queries
) ENGINE=InnoDB;

CREATE TABLE deployment_steps (
  id              BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
  deployment_id   BIGINT UNSIGNED NOT NULL,
  step_index      TINYINT UNSIGNED NOT NULL,
  step_name       VARCHAR(32) NOT NULL,              -- 'drop-in', 'mid-game', 'champion'
  target_weight   TINYINT UNSIGNED NOT NULL,
  hold_seconds    INT UNSIGNED NOT NULL,
  status ENUM('pending','running','passed','failed','skipped') NOT NULL DEFAULT 'pending',
  started_at      DATETIME(3) NULL,
  finished_at     DATETIME(3) NULL,
  UNIQUE KEY uq_step (deployment_id, step_index),
  CONSTRAINT fk_step_dep FOREIGN KEY (deployment_id) REFERENCES deployments(id) ON DELETE CASCADE
) ENGINE=InnoDB;

-- Every metric evaluation, pass or fail: this is the evidence behind a rollback
CREATE TABLE analysis_results (
  id                  BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
  deployment_step_id  BIGINT UNSIGNED NOT NULL,
  check_id            INT UNSIGNED    NOT NULL,
  observed_value      DECIMAL(18,6) NULL,
  baseline_value      DECIMAL(18,6) NULL,
  outcome             ENUM('pass','fail','inconclusive') NOT NULL,  -- inconclusive = couldn't measure (never counts as pass)
  passed              BOOLEAN AS (outcome = 'pass') STORED,
  detail              VARCHAR(500) NULL,             -- human-readable: "error_rate: 0.081 (limit lt 0.01)"
  error_message       TEXT NULL,                     -- e.g. Prometheus unreachable
  evaluated_at        DATETIME(3) NOT NULL,
  CONSTRAINT fk_result_step  FOREIGN KEY (deployment_step_id) REFERENCES deployment_steps(id) ON DELETE CASCADE,
  CONSTRAINT fk_result_check FOREIGN KEY (check_id) REFERENCES analysis_checks(id),
  KEY ix_result_step (deployment_step_id, check_id, evaluated_at)
) ENGINE=InnoDB;

-- ---------------------------------------------------------------------
-- Concurrency: one active rollout per service+environment (a lease)
-- Acquire:  INSERT ... ON DUPLICATE KEY UPDATE only if expired (see db/queries)
-- ---------------------------------------------------------------------
CREATE TABLE deploy_locks (
  service_id      INT UNSIGNED    NOT NULL,
  environment_id  INT UNSIGNED    NOT NULL,
  deployment_id   BIGINT UNSIGNED NOT NULL,
  holder          VARCHAR(64)     NOT NULL,          -- controller pod name
  acquired_at     DATETIME(3)     NOT NULL,
  expires_at      DATETIME(3)     NOT NULL,          -- renewed with each heartbeat
  PRIMARY KEY (service_id, environment_id),
  CONSTRAINT fk_lock_dep FOREIGN KEY (deployment_id) REFERENCES deployments(id)
) ENGINE=InnoDB;

-- ---------------------------------------------------------------------
-- Change management: freezes ("no deploys during ranked finals") and approvals
-- ---------------------------------------------------------------------
CREATE TABLE freeze_windows (
  id              INT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
  environment_id  INT UNSIGNED NOT NULL,
  service_id      INT UNSIGNED NULL,                 -- NULL = all services
  name            VARCHAR(96)  NOT NULL,             -- 'ALGS Finals weekend', 'Patch day +2h'
  starts_at       DATETIME(3)  NOT NULL,
  ends_at         DATETIME(3)  NOT NULL,
  reason          VARCHAR(255) NOT NULL,
  allow_hotfix    BOOLEAN      NOT NULL DEFAULT TRUE, -- hotfixes may override WITH approval
  created_by      VARCHAR(64)  NOT NULL,
  CONSTRAINT fk_freeze_env FOREIGN KEY (environment_id) REFERENCES environments(id),
  CONSTRAINT fk_freeze_svc FOREIGN KEY (service_id)     REFERENCES services(id),
  CONSTRAINT ck_freeze_range CHECK (ends_at > starts_at),
  KEY ix_freeze_active (environment_id, starts_at, ends_at)
) ENGINE=InnoDB;

CREATE TABLE approvals (
  id             BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
  deployment_id  BIGINT UNSIGNED NOT NULL,
  approval_type  ENUM('promotion','freeze_override','rollback') NOT NULL,
  step_index     TINYINT UNSIGNED NULL,
  requested_by   VARCHAR(64) NOT NULL,              -- may be 'mcp:claude' when an agent proposes it
  requested_at   DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
  decision       ENUM('pending','approved','rejected','expired') NOT NULL DEFAULT 'pending',
  decided_by     VARCHAR(64) NULL,                  -- must be a human; enforce in code
  decided_at     DATETIME(3) NULL,
  channel        ENUM('cli','api','mcp','github') NOT NULL,
  comment        VARCHAR(500) NULL,
  CONSTRAINT fk_approval_dep FOREIGN KEY (deployment_id) REFERENCES deployments(id),
  KEY ix_approval_pending (decision, requested_at),
  KEY ix_approval_dep (deployment_id)
) ENGINE=InnoDB;

-- ---------------------------------------------------------------------
-- Migration safety gate (expand/contract checker output)
-- ---------------------------------------------------------------------
CREATE TABLE migration_checks (
  id                      BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
  release_id              BIGINT UNSIGNED NOT NULL,
  migration_file          VARCHAR(255) NOT NULL,
  is_backward_compatible  BOOLEAN NOT NULL,
  violations              JSON NULL,                 -- [{"rule":"no_column_rename","line":12,"detail":"..."}]
  checked_at              DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
  CONSTRAINT fk_mig_release FOREIGN KEY (release_id) REFERENCES releases(id),
  KEY ix_mig_release (release_id)
) ENGINE=InnoDB;

-- ---------------------------------------------------------------------
-- AI layer: plain-English rollback explanations posted to the PR
-- ---------------------------------------------------------------------
CREATE TABLE ai_explanations (
  id                 BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
  deployment_id      BIGINT UNSIGNED NOT NULL,
  model              VARCHAR(64) NOT NULL,
  input_tokens       INT UNSIGNED NULL,
  output_tokens      INT UNSIGNED NULL,
  summary            TEXT NOT NULL,
  persona            ENUM('professional','caster') NOT NULL DEFAULT 'professional',
  posted_to_pr       BOOLEAN NOT NULL DEFAULT FALSE,
  github_comment_url VARCHAR(255) NULL,
  created_at         DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
  CONSTRAINT fk_ai_dep FOREIGN KEY (deployment_id) REFERENCES deployments(id),
  KEY ix_ai_dep (deployment_id)
) ENGINE=InnoDB;

-- ---------------------------------------------------------------------
-- Append-only audit log. Every state change, every human/agent action.
-- App user gets INSERT + SELECT only on this table (see grants below).
-- ---------------------------------------------------------------------
CREATE TABLE audit_events (
  id             BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
  occurred_at    DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
  actor          VARCHAR(64) NOT NULL,              -- 'kevin', 'github-actions', 'controller-7f9c', 'mcp:claude'
  actor_type     ENUM('human','system','ai_agent') NOT NULL,
  action         VARCHAR(64) NOT NULL,              -- 'deployment.created', 'step.passed', 'rollback.started', 'freeze.overridden'
  deployment_id  BIGINT UNSIGNED NULL,
  payload        JSON NULL,
  KEY ix_audit_dep (deployment_id, occurred_at),
  KEY ix_audit_actor (actor_type, actor, occurred_at)
) ENGINE=InnoDB;

-- ---------------------------------------------------------------------
-- DORA metrics, per environment per day
-- lead_time = PR merge (release.created_at) -> deployment finished
-- ---------------------------------------------------------------------
CREATE OR REPLACE VIEW v_dora_daily AS
SELECT
  d.environment_id,
  DATE(d.finished_at)                                            AS day,
  SUM(d.status = 'succeeded')                                    AS deployments_succeeded,
  SUM(d.status IN ('rolled_back','failed'))                      AS deployments_failed,
  ROUND(SUM(d.status IN ('rolled_back','failed')) / COUNT(*), 4) AS change_failure_rate,
  ROUND(AVG(CASE WHEN d.status = 'succeeded'
                 THEN TIMESTAMPDIFF(SECOND, r.created_at, d.finished_at) END) / 60, 1) AS avg_lead_time_min,
  ROUND(AVG(CASE WHEN d.status = 'rolled_back'
                 THEN TIMESTAMPDIFF(SECOND, d.started_at, d.finished_at) END) / 60, 1) AS avg_time_to_recover_min
FROM deployments d
JOIN releases r ON r.id = d.release_id
WHERE d.finished_at IS NOT NULL
  AND d.status IN ('succeeded','rolled_back','failed')
GROUP BY d.environment_id, DATE(d.finished_at);

-- ---------------------------------------------------------------------
-- Least-privilege MySQL users (app, deployer, grafana_ro) are created by
-- `python tools/migrate.py bootstrap-users`, with passwords from .env /
-- Kubernetes Secrets. Notably the deployer gets NO UPDATE/DELETE on
-- audit_events, so the audit log is append-only by permission.
-- ---------------------------------------------------------------------
