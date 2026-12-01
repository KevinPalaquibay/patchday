# Runbook: Prometheus is down or has no data

**Symptoms:** rollouts end with *"could not verify health ... no passing result for ..."*, and check results show
`metrics unavailable: ...` or `no data for canary yet`.

**This is the system working as designed:** PatchDay never promotes what it can't measure.

1. Prometheus up? `kubectl -n monitoring get pods` → `prometheus-kps-prometheus-0` Running.
2. Targets scraped? http://localhost:30090/targets → the `podMonitor/patchday-*` entries should be UP.
3. Metrics have the right version? In Prometheus, run `sum by (version) (rate(http_requests_total{namespace="patchday-prod"}[2m]))`.
   You should see both the stable and the canary version.
4. No traffic? Canary error rate is `0/0` → no data. Run `make loadgen`.
5. Pod restart check: needs kube-state-metrics with `metricLabelsAllowlist` (see `kube-prometheus-stack-values.yaml`).
   Check `kube_pod_labels{label_version!=""}` returns series.
