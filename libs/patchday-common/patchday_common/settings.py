from urllib.parse import quote_plus

from pydantic_settings import BaseSettings, SettingsConfigDict


class CommonSettings(BaseSettings):
    """Settings every service shares. Values come from env vars (or .env locally).

    APP_VERSION and BAD_RELEASE are baked into the image at build time
    (see docker/Dockerfile.service), so a canary really is different code.
    """

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    service_name: str = "unknown"
    app_version: str = "dev"
    bad_release: str = ""
    environment: str = "dev"
    log_level: str = "INFO"

    mysql_host: str = "localhost"
    mysql_port: int = 3306
    mysql_user: str = "root"
    mysql_password: str = "devpass"
    mysql_database: str = "app_dev"          # each app/service sets its own (e.g. apex_tracker_prod via Helm)

    redis_url: str = "redis://localhost:6379/0"

    def mysql_url(self) -> str:
        return (
            f"mysql+pymysql://{quote_plus(self.mysql_user)}:{quote_plus(self.mysql_password)}"
            f"@{self.mysql_host}:{self.mysql_port}/{self.mysql_database}?charset=utf8mb4"
        )

    def is_bad(self, name: str) -> bool:
        """True when this image was built as the named bad release."""
        return self.bad_release == name
