from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import URL


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    bot_token: SecretStr = Field(default=SecretStr(""))
    admin_ids: set[int] = Field(default_factory=set)
    postgres_host: str = "postgres"
    postgres_port: int = 5432
    postgres_db: str = "verve"
    postgres_user: str = "verve"
    postgres_password: SecretStr = Field(default=SecretStr(""))
    redis_url: SecretStr = Field(default=SecretStr("redis://redis:6379/0"))
    default_timezone: str = "Europe/Moscow"
    support_username: str = Field(default="ryuwork", pattern=r"^@?[A-Za-z0-9_]{5,32}$")
    openai_api_key: SecretStr | None = None
    tts_provider: str | None = None
    elevenlabs_api_key: SecretStr | None = None
    yookassa_shop_id: str | None = None
    yookassa_secret_key: SecretStr | None = None
    base_url: str | None = None

    @field_validator("default_timezone")
    @classmethod
    def validate_timezone(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except (ValueError, ZoneInfoNotFoundError):
            raise ValueError("use an IANA timezone") from None
        return value

    @property
    def database_url(self) -> URL:
        return URL.create(
            "postgresql+asyncpg",
            username=self.postgres_user,
            password=self.postgres_password.get_secret_value(),
            host=self.postgres_host,
            port=self.postgres_port,
            database=self.postgres_db,
        )

    @property
    def support_url(self) -> str:
        return f"https://t.me/{self.support_username.lstrip('@')}"
