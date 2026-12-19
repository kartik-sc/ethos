from functools import lru_cache
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

Environment = Literal["development", "test", "production"]
LogLevel = Literal["DEBUG", "INFO", "WARNING", "ERROR"]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=("../.env", ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
        hide_input_in_errors=True,
    )

    environment: Environment = "development"
    log_level: LogLevel = "INFO"
    database_url: SecretStr
    default_timezone: str = "Asia/Kolkata"
    worker_heartbeat_seconds: int = Field(default=30, ge=5, le=300)
    file_storage_dir: Path = Path("data/files")

    # Sign-in. Google is the only human login; OWNER_EMAIL is the one identity it admits.
    public_base_url: str = "http://localhost:8080"
    extra_allowed_origins: str = ""
    google_client_id: str | None = None
    google_client_secret: SecretStr | None = None
    owner_email: str | None = None
    session_idle_days: int = Field(default=14, ge=1, le=90)
    session_max_days: int = Field(default=30, ge=1, le=90)
    # A local-only shortcut for running without Google credentials. Refused outside development.
    auth_dev_login: bool = False

    @field_validator("database_url")
    @classmethod
    def require_psycopg_driver(cls, value: SecretStr) -> SecretStr:
        if not value.get_secret_value().startswith("postgresql+psycopg://"):
            raise ValueError("must use the postgresql+psycopg:// scheme")
        return value

    @field_validator("public_base_url")
    @classmethod
    def require_bare_http_origin(cls, value: str) -> str:
        parts = urlsplit(value)
        if parts.scheme not in ("http", "https") or not parts.netloc or parts.path.strip("/"):
            raise ValueError("must be a bare http(s) origin such as https://ethos.example.com")
        return f"{parts.scheme}://{parts.netloc}"

    @field_validator("owner_email")
    @classmethod
    def normalise_owner_email(cls, value: str | None) -> str | None:
        email = (value or "").strip().lower()
        if not email:
            return None
        if "@" not in email:
            raise ValueError("must be an email address")
        return email

    @field_validator("google_client_id", "google_client_secret", mode="before")
    @classmethod
    def blank_means_unset(cls, value: object) -> object:
        # `.env` files and compose pass unset variables through as empty strings.
        return None if isinstance(value, str) and not value.strip() else value

    @field_validator("default_timezone")
    @classmethod
    def require_known_timezone(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError(f"unknown IANA timezone: {value}") from exc
        return value

    @model_validator(mode="after")
    def check_sign_in_configuration(self) -> "Settings":
        if self.auth_dev_login and self.environment != "development":
            raise ValueError("AUTH_DEV_LOGIN is only allowed when ENVIRONMENT=development")
        if self.session_idle_days > self.session_max_days:
            raise ValueError("SESSION_IDLE_DAYS cannot exceed SESSION_MAX_DAYS")
        if self.environment == "production":
            missing = [
                name
                for name, value in (
                    ("GOOGLE_CLIENT_ID", self.google_client_id),
                    ("GOOGLE_CLIENT_SECRET", self.google_client_secret),
                    ("OWNER_EMAIL", self.owner_email),
                )
                if value is None
            ]
            if missing:
                raise ValueError(f"production requires {', '.join(missing)}")
            if not self.public_base_url.startswith("https://"):
                raise ValueError("production requires an https PUBLIC_BASE_URL")
        return self

    @property
    def google_enabled(self) -> bool:
        return None not in (self.google_client_id, self.google_client_secret, self.owner_email)

    @property
    def cookies_secure(self) -> bool:
        return self.public_base_url.startswith("https://")

    @property
    def session_cookie_name(self) -> str:
        # The __Host- prefix makes browsers refuse a cookie planted by a sibling subdomain.
        return "__Host-ethos_session" if self.cookies_secure else "ethos_session"

    @property
    def google_redirect_uri(self) -> str:
        return f"{self.public_base_url}/api/v1/auth/google/callback"

    @property
    def allowed_origins(self) -> frozenset[str]:
        extra = {origin.strip().rstrip("/") for origin in self.extra_allowed_origins.split(",")}
        origins = {self.public_base_url, *extra} - {""}
        if self.environment == "development":
            origins |= {
                f"http://{host}:{port}"
                for host in ("localhost", "127.0.0.1")
                for port in (3000, 8080)
            }
        return frozenset(origins)


@lru_cache
def get_settings() -> Settings:
    return Settings()
