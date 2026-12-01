import json
import socket

from patchday_common.settings import CommonSettings


class DeployerSettings(CommonSettings):
    service_name: str = "deployer"
    mysql_database: str = "patchday_platform"

    # "kubernetes" for real; "dry-run" for docker-compose (logs instead of acting)
    traffic_mode: str = "kubernetes"
    kube_in_cluster: bool = True
    readiness_timeout_s: int = 240
    min_total_replicas: int = 4

    # "prometheus" for real; "always-pass" for docker-compose demos
    analysis_mode: str = "prometheus"
    prometheus_url: str = "http://kps-prometheus.monitoring:9090"

    run_engine: bool = True
    controller_id: str = socket.gethostname()
    eval_interval_s: int = 30
    tick_s: float = 5.0
    lease_s: int = 60
    stale_after_s: int = 90
    approval_timeout_s: int = 7200
    inconclusive_grace_s: int = 180
    max_concurrent: int = 4

    # JSON: {"<token>": {"actor": "kevin", "role": "admin", "actor_type": "human"}, ...}
    # Generate with: python tools/gen_tokens.py
    deployer_api_tokens: str = "{}"

    github_token: str = ""
    github_repo: str = ""          # "KevinPalaquibay/patchday"

    anthropic_api_key: str = ""
    anthropic_model: str = "claude-haiku-5-5"
    explainer_persona: str = "professional"   # or "caster"

    public_url: str = "http://localhost:30080"

    def token_table(self) -> dict:
        try:
            return json.loads(self.deployer_api_tokens or "{}")
        except json.JSONDecodeError as exc:
            raise ValueError("DEPLOYER_API_TOKENS is not valid JSON; regenerate with tools/gen_tokens.py") from exc
