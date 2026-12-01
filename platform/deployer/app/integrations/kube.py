"""Replica-ratio canaries on plain Kubernetes (no service mesh needed).

Each service has ONE Service selecting `app=<service>`, and two Deployments:
    <service>          labels app=<service>, track=stable, version=<old>
    <service>-canary   labels app=<service>, track=canary, version=<new>
Traffic splits by pod count: 1 canary pod + 9 stable pods ~= 10%.

Trade-off (see docs/adr/0002): weights are approximate (they're pod ratios)
and you need enough replicas for small percentages. A service mesh or Argo
Rollouts gives exact weights; this keeps the moving parts visible.
"""

from __future__ import annotations

import copy
import logging
import math
import time

from ..domain import Deployment
from .traffic import KeepAlive, TrafficError

log = logging.getLogger("deployer.kube")
TOTAL_ANNOTATION = "patchday.dev/total-replicas"


class KubeTraffic:
    def __init__(self, in_cluster: bool = True, readiness_timeout_s: int = 240, min_total_replicas: int = 4) -> None:
        from kubernetes import client, config

        if in_cluster:
            config.load_incluster_config()
        else:
            config.load_kube_config()
        self.apps = client.AppsV1Api()
        self.core = client.CoreV1Api()
        self.api = client.ApiClient()
        self.client = client
        self.timeout_s = readiness_timeout_s
        self.min_total = min_total_replicas

    # ------------------------------------------------------------------
    def _read(self, name: str, namespace: str):
        from kubernetes.client.rest import ApiException

        try:
            return self.apps.read_namespaced_deployment(name, namespace)
        except ApiException as exc:
            if exc.status == 404:
                return None
            raise TrafficError(f"read {namespace}/{name}: {exc.reason}") from exc

    def _stable(self, dep: Deployment):
        stable = self._read(dep.service_name, dep.namespace)
        if stable is None:
            raise TrafficError(f"stable deployment {dep.namespace}/{dep.service_name} not found (did you run `make deploy-apps`?)")
        return stable

    def _total(self, stable) -> int:
        annotations = stable.metadata.annotations or {}
        return max(self.min_total, int(annotations.get(TOTAL_ANNOTATION, stable.spec.replicas or 1)))

    def _patch(self, name: str, namespace: str, body: dict) -> None:
        from kubernetes.client.rest import ApiException

        try:
            self.apps.patch_namespaced_deployment(name, namespace, body)
        except ApiException as exc:
            raise TrafficError(f"patch {namespace}/{name}: {exc.reason}") from exc

    def _set_image(self, name: str, namespace: str, image: str, version: str, replicas: int | None = None) -> None:
        container = self._read(name, namespace).spec.template.spec.containers[0].name
        body: dict = {
            "spec": {
                "template": {
                    "metadata": {"labels": {"version": version}},
                    "spec": {"containers": [{"name": container, "image": image, "env": [{"name": "APP_VERSION", "value": version}]}]},
                }
            }
        }
        if replicas is not None:
            body["spec"]["replicas"] = replicas
        self._patch(name, namespace, body)

    def _scale(self, name: str, namespace: str, replicas: int) -> None:
        self._patch(name, namespace, {"spec": {"replicas": replicas}})

    def _wait_ready(self, name: str, namespace: str, keepalive: KeepAlive) -> None:
        deadline = time.monotonic() + self.timeout_s
        while time.monotonic() < deadline:
            d = self._read(name, namespace)
            if d is None:
                return
            want = d.spec.replicas or 0
            s = d.status
            if (
                (s.observed_generation or 0) >= d.metadata.generation
                and (s.updated_replicas or 0) == want
                and (s.available_replicas or 0) == want
                and (s.replicas or 0) == want
            ):
                return
            keepalive()
            time.sleep(3)
        raise TrafficError(f"{namespace}/{name} not ready after {self.timeout_s}s (crashing pods? check `kubectl -n {namespace} get pods`)")

    def _ensure_canary(self, dep: Deployment, stable, replicas: int) -> None:
        name = f"{dep.service_name}-canary"
        existing = self._read(name, dep.namespace)
        if existing is not None:
            current_image = existing.spec.template.spec.containers[0].image
            if current_image != dep.image:
                self._set_image(name, dep.namespace, dep.image, dep.version, replicas)
            else:
                self._scale(name, dep.namespace, replicas)
            return

        body = self.api.sanitize_for_serialization(stable)
        body = copy.deepcopy(body)
        meta = body["metadata"]
        for key in ("resourceVersion", "uid", "creationTimestamp", "generation", "managedFields", "selfLink"):
            meta.pop(key, None)
        body.pop("status", None)
        meta["name"] = name
        meta.setdefault("labels", {}).update({"track": "canary", "version": dep.version})
        meta["annotations"] = {"patchday.dev/deployment-id": str(dep.id)}
        meta["labels"].pop("app.kubernetes.io/managed-by", None)    # Helm doesn't own the canary
        body["spec"]["replicas"] = replicas
        body["spec"]["selector"]["matchLabels"]["track"] = "canary"
        pod_meta = body["spec"]["template"]["metadata"]
        pod_meta.setdefault("labels", {}).update({"track": "canary", "version": dep.version})
        container = body["spec"]["template"]["spec"]["containers"][0]
        container["image"] = dep.image
        env = [e for e in container.get("env", []) if e.get("name") != "APP_VERSION"]
        container["env"] = env + [{"name": "APP_VERSION", "value": dep.version}]
        try:
            self.apps.create_namespaced_deployment(dep.namespace, body)
        except Exception as exc:  # noqa: BLE001
            raise TrafficError(f"create canary: {exc}") from exc

    # ------------------------------------------------------------------ TrafficManager
    def prepare(self, dep: Deployment) -> tuple[str | None, str | None]:
        stable = self._stable(dep)
        annotations = stable.metadata.annotations or {}
        if TOTAL_ANNOTATION not in annotations:
            self._patch(dep.service_name, dep.namespace, {"metadata": {"annotations": {TOTAL_ANNOTATION: str(self._total(stable))}}})
        labels = stable.spec.template.metadata.labels or {}
        return stable.spec.template.spec.containers[0].image, labels.get("version")

    def apply_weight(self, dep: Deployment, weight: int, keepalive: KeepAlive) -> None:
        stable = self._stable(dep)
        total = self._total(stable)
        if dep.strategy == "rolling" or weight >= 100:
            # Rolling update / final step: the stable Deployment itself runs the new version.
            # Workers keep their own replica count (apex-ingest must stay at exactly 1).
            replicas = None if dep.strategy == "rolling" else total
            self._set_image(dep.service_name, dep.namespace, dep.image, dep.version, replicas)
            self._wait_ready(dep.service_name, dep.namespace, keepalive)
            if dep.strategy != "rolling" and self._read(f"{dep.service_name}-canary", dep.namespace) is not None:
                self._scale(f"{dep.service_name}-canary", dep.namespace, 0)
            return
        canary_n = min(total - 1, max(1, math.ceil(total * weight / 100)))
        self._ensure_canary(dep, stable, canary_n)
        self._wait_ready(f"{dep.service_name}-canary", dep.namespace, keepalive)
        self._scale(dep.service_name, dep.namespace, total - canary_n)
        self._wait_ready(dep.service_name, dep.namespace, keepalive)
        log.info("%s/%s: %d canary + %d stable (~%d%%)", dep.namespace, dep.service_name, canary_n, total - canary_n, weight)

    def promote(self, dep: Deployment, keepalive: KeepAlive) -> None:
        self._delete_canary(dep)

    def rollback(self, dep: Deployment, keepalive: KeepAlive) -> None:
        stable = self._stable(dep)
        total = self._total(stable)
        current_image = stable.spec.template.spec.containers[0].image
        if dep.previous_image and current_image != dep.previous_image:
            # We had already moved stable to the new version (rolling, or failed at 100%)
            replicas = None if dep.strategy == "rolling" else total
            self._set_image(dep.service_name, dep.namespace, dep.previous_image, dep.baseline_version or "previous", replicas)
        else:
            self._scale(dep.service_name, dep.namespace, total)
        self._wait_ready(dep.service_name, dep.namespace, keepalive)
        self._delete_canary(dep)

    def _delete_canary(self, dep: Deployment) -> None:
        from kubernetes.client.rest import ApiException

        try:
            self.apps.delete_namespaced_deployment(f"{dep.service_name}-canary", dep.namespace)
        except ApiException as exc:
            if exc.status != 404:
                raise TrafficError(f"delete canary: {exc.reason}") from exc

    def diagnostics(self, dep: Deployment) -> dict:
        """Pod status + logs for the explainer. The ACTUAL traffic share is the pod ratio,
        which can differ from the step's target (1 of 4 pods = 25%, not 10%)."""
        pods = self.core.list_namespaced_pod(dep.namespace, label_selector=f"app={dep.service_name}")
        info, canary, stable, logs = [], 0, 0, []
        for pod in pods.items:
            labels = pod.metadata.labels or {}
            statuses = pod.status.container_statuses or []
            cs = statuses[0] if statuses else None
            last = cs.last_state.terminated if cs and cs.last_state and cs.last_state.terminated else None
            waiting = cs.state.waiting.reason if cs and cs.state and cs.state.waiting else None
            ready = bool(cs and cs.ready)
            is_new = labels.get("version") == dep.version
            entry = {
                "name": pod.metadata.name, "track": labels.get("track"), "version": labels.get("version"),
                "ready": ready, "restarts": cs.restart_count if cs else 0, "waiting": waiting,
                # e.g. {"reason": "OOMKilled", "exit_code": 137}: the app can't log its own OOM kill
                "last_termination": {"reason": last.reason, "exit_code": last.exit_code} if last else None,
            }
            info.append(entry)
            if pod.status.phase == "Running":
                if labels.get("track") == "canary":
                    canary += 1
                else:
                    stable += 1
            if is_new and len(logs) < 2:
                try:
                    text = self.core.read_namespaced_pod_log(pod.metadata.name, dep.namespace, tail_lines=60)
                    logs.append(f"--- {pod.metadata.name} ---\n{text}")
                    if entry["restarts"]:
                        prev = self.core.read_namespaced_pod_log(pod.metadata.name, dep.namespace, tail_lines=30, previous=True)
                        logs.append(f"--- {pod.metadata.name} (before its last restart) ---\n{prev}")
                except Exception as exc:  # noqa: BLE001
                    logs.append(f"--- {pod.metadata.name}: could not read logs ({exc}) ---")
        total = canary + stable
        if dep.strategy == "rolling":
            share = 100.0 if any(p["version"] == dep.version for p in info) else 0.0
        else:
            share = round(100 * canary / total, 1) if total else float(dep.current_weight)
        return {"logs": "\n".join(logs)[-12000:], "pods": info, "canary_pods": canary, "stable_pods": stable,
                "canary_share_percent": share}
