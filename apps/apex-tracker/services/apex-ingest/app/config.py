from patchday_common.settings import CommonSettings


class IngestSettings(CommonSettings):
    service_name: str = "apex-ingest"
    mysql_database: str = "apex_tracker_dev"

    # Point at the mock (default) or the real API by changing this one URL.
    apex_api_base_url: str = "http://localhost:8000"
    apex_api_key: str = "dev-key"

    # The real API allows 5 req/s per key ACROSS ALL endpoints. Stay under it.
    requests_per_second: float = 4.0
    max_retries: int = 5
    request_timeout_s: float = 10.0

    players_batch_size: int = 20
    players_every_s: int = 60          # check who is due; each player has its own poll_interval_s
    predator_every_s: int = 900
    maprotation_every_s: int = 300
    servers_every_s: int = 300
    leaderboard_every_s: int = 300
    snapshot_retention_days: int = 90

    metrics_port: int = 9100
