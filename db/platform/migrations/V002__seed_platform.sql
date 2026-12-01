-- Seed data for local (kind) development

INSERT INTO environments (name, kube_context, kube_namespace, requires_approval) VALUES
  ('staging', 'kind-patchday', 'patchday-staging', FALSE),
  ('prod',    'kind-patchday', 'patchday-prod',    TRUE);

INSERT INTO services (name, repo, helm_chart, owner_team) VALUES
  ('profiles',    'github.com/KevinPalaquibay/patchday', 'deploy/helm/charts/profiles',    'player-platform'),
  ('leaderboard', 'github.com/KevinPalaquibay/patchday', 'deploy/helm/charts/leaderboard', 'player-platform'),
  ('matchmaking', 'github.com/KevinPalaquibay/patchday', 'deploy/helm/charts/matchmaking', 'match-services'),
  ('apex-ingest', 'github.com/KevinPalaquibay/patchday', 'deploy/helm/charts/apex-ingest', 'data');

-- Apex-flavored rollout steps for prod: drop-in -> mid-game (human approval) -> champion
INSERT INTO rollout_policies (service_id, environment_id, strategy, steps_json)
SELECT s.id, e.id, 'canary',
       JSON_ARRAY(
         JSON_OBJECT('name','drop-in',  'weight',10,  'hold_s',120),
         JSON_OBJECT('name','mid-game', 'weight',50,  'hold_s',300, 'approval', TRUE),
         JSON_OBJECT('name','champion', 'weight',100, 'hold_s',0))
FROM services s CROSS JOIN environments e
WHERE e.name = 'prod' AND s.name IN ('profiles','leaderboard','matchmaking');


-- Staging: faster, no approval
INSERT INTO rollout_policies (service_id, environment_id, strategy, steps_json)
SELECT s.id, e.id, 'canary',
       JSON_ARRAY(
         JSON_OBJECT('name','drop-in',  'weight',25,  'hold_s',60),
         JSON_OBJECT('name','champion', 'weight',100, 'hold_s',0))
FROM services s CROSS JOIN environments e
WHERE e.name = 'staging' AND s.name IN ('profiles','leaderboard','matchmaking');

-- apex-ingest is a worker (no HTTP traffic to split), so it uses a rolling update
-- gated on ingest health instead of traffic weights.
INSERT INTO rollout_policies (service_id, environment_id, strategy, steps_json)
SELECT s.id, e.id, 'rolling', JSON_ARRAY(JSON_OBJECT('name','full-squad','weight',100,'hold_s',600))
FROM services s CROSS JOIN environments e
WHERE s.name = 'apex-ingest';

-- Health checks shared by the HTTP services
-- Placeholders: {{namespace}} (patchday-prod...), {{service}}, {{version}} (canary's, or stable's for the baseline)
INSERT INTO analysis_checks (policy_id, metric_name, promql, comparator, threshold, compare_to_baseline, failure_limit)
SELECT p.id, 'error_rate',
  -- `or vector(0)`: a healthy canary has NO 5xx series at all, which would otherwise read as "no data"
  '(sum(rate(http_requests_total{namespace="{{namespace}}",service="{{service}}",version="{{version}}",status=~"5.."}[2m])) or vector(0)) / sum(rate(http_requests_total{namespace="{{namespace}}",service="{{service}}",version="{{version}}"}[2m]))',
  'lt', 0.01, FALSE, 2
FROM rollout_policies p WHERE p.strategy = 'canary';

INSERT INTO analysis_checks (policy_id, metric_name, promql, comparator, threshold, compare_to_baseline, failure_limit)
SELECT p.id, 'p99_latency_ratio',
  'histogram_quantile(0.99, sum by (le) (rate(http_request_duration_seconds_bucket{namespace="{{namespace}}",service="{{service}}",version="{{version}}"}[2m])))',
  'lt', 1.5, TRUE, 2   -- canary p99 must be < 1.5x the stable version's p99
FROM rollout_policies p WHERE p.strategy = 'canary';

INSERT INTO analysis_checks (policy_id, metric_name, promql, comparator, threshold, compare_to_baseline, failure_limit)
SELECT p.id, 'pod_restarts',
  -- restarts metric has no version label, so join it to pod labels
  -- (kube-state-metrics needs --metric-labels-allowlist=pods=[app,version])
  'sum(increase(kube_pod_container_status_restarts_total{namespace="{{namespace}}"}[5m]) * on(namespace,pod) group_left() kube_pod_labels{namespace="{{namespace}}",label_app="{{service}}",label_version="{{version}}"})',
  'lt', 1, FALSE, 1
FROM rollout_policies p;

-- Matchmaking-specific: share of tickets that time out instead of matching
INSERT INTO analysis_checks (policy_id, metric_name, promql, comparator, threshold, compare_to_baseline, failure_limit)
SELECT p.id, 'queue_timeout_rate',
  '(sum(rate(matchmaking_tickets_resolved_total{namespace="{{namespace}}",outcome="timed_out",version="{{version}}"}[3m])) or vector(0)) / sum(rate(matchmaking_tickets_resolved_total{namespace="{{namespace}}",version="{{version}}"}[3m]))',
  'lt', 0.10, FALSE, 2
FROM rollout_policies p JOIN services s ON s.id = p.service_id WHERE s.name = 'matchmaking';

-- Ingest-specific checks
INSERT INTO analysis_checks (policy_id, metric_name, promql, comparator, threshold, compare_to_baseline, failure_limit)
SELECT p.id, 'outbound_429_rate',
  '(sum(rate(apex_api_responses_total{namespace="{{namespace}}",status="429",version="{{version}}"}[5m])) or vector(0)) / sum(rate(apex_api_responses_total{namespace="{{namespace}}",version="{{version}}"}[5m]))',
  'lt', 0.02, FALSE, 1
FROM rollout_policies p JOIN services s ON s.id = p.service_id WHERE s.name = 'apex-ingest';

INSERT INTO analysis_checks (policy_id, metric_name, promql, comparator, threshold, compare_to_baseline, failure_limit)
SELECT p.id, 'parse_errors',
  '(sum(increase(apex_ingest_parse_errors_total{namespace="{{namespace}}",version="{{version}}"}[5m])) or vector(0))',
  'lt', 1, FALSE, 1
FROM rollout_policies p JOIN services s ON s.id = p.service_id WHERE s.name = 'apex-ingest';

-- Example freeze: a pro tournament weekend (placeholder dates; set real ones)
INSERT INTO freeze_windows (environment_id, service_id, name, starts_at, ends_at, reason, allow_hotfix, created_by)
SELECT id, NULL, 'Pro tournament weekend', '2027-01-29 00:00:00', '2027-02-01 00:00:00',
       'Peak traffic: no non-hotfix deploys', TRUE, 'kevin'
FROM environments WHERE name = 'prod';
