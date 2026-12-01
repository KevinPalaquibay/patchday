-- Platform seed: the environments PatchDay deploys to. Nothing app-specific.
-- Services, their rollout steps and health checks are REGISTERED by each app:
--     bin/pdctl service register apps/<app>/services/<service>/service.yaml
-- (see docs/onboarding-a-service.md)

INSERT INTO environments (name, kube_context, kube_namespace, requires_approval) VALUES
  ('staging', 'kind-patchday', 'patchday-staging', FALSE),
  ('prod',    'kind-patchday', 'patchday-prod',    TRUE);
