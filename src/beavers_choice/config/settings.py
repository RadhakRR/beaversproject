"""Validated configuration loaded from environment and an optional local .env."""

from typing import Literal

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Environment variables override .env; defaults keep the foundation local."""

    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", extra="ignore", frozen=True
    )

    openai_api_key: SecretStr = Field(default=SecretStr(""), repr=False)
    openai_model: str = "gpt-6-luna"
    llm_enabled: bool = True
    llm_max_steps: int = Field(default=3, ge=2, le=10)
    llm_max_tool_calls: int = Field(default=2, ge=1, le=10)
    llm_timeout_seconds: float = Field(default=30, gt=0, le=120, allow_inf_nan=False)
    llm_max_output_tokens: int = Field(default=1024, ge=128, le=4096)
    inquiry_max_steps: int = Field(default=8, ge=5, le=20)
    inquiry_max_tool_calls: int = Field(default=6, ge=3, le=16)
    inquiry_max_output_tokens: int = Field(default=2048, ge=512, le=8192)
    inventory_max_steps: int = Field(default=6, ge=5, le=12)
    inventory_max_tool_calls: int = Field(default=4, ge=4, le=8)
    inventory_max_output_tokens: int = Field(default=4096, ge=1024, le=8192)
    procurement_max_steps: int = Field(default=6, ge=5, le=12)
    procurement_max_tool_calls: int = Field(default=4, ge=4, le=8)
    procurement_max_output_tokens: int = Field(default=4096, ge=1024, le=8192)
    logistics_max_steps: int = Field(default=6, ge=5, le=12)
    logistics_max_tool_calls: int = Field(default=4, ge=4, le=8)
    logistics_max_output_tokens: int = Field(default=8192, ge=1024, le=16384)
    pricing_max_steps: int = Field(default=9, ge=8, le=14)
    pricing_max_tool_calls: int = Field(default=7, ge=7, le=10)
    pricing_max_output_tokens: int = Field(default=8192, ge=2048, le=16384)
    sales_max_steps: int = Field(default=6, ge=5, le=12)
    sales_max_tool_calls: int = Field(default=4, ge=4, le=8)
    sales_max_output_tokens: int = Field(default=8192, ge=2048, le=16384)
    communication_max_steps: int = Field(default=5, ge=4, le=10)
    communication_max_tool_calls: int = Field(default=3, ge=3, le=8)
    communication_max_output_tokens: int = Field(default=4096, ge=1024, le=8192)
    communication_send_mode: Literal["simulation"] = "simulation"
    database_url: str = "sqlite:///./data/beavers.db"
    workflow_db_url: str = "sqlite:///./data/workflows.db"
    application_profile: Literal['legacy','fulfillment'] = 'legacy'
    fulfillment_database_url: str = 'sqlite:///./data/fulfillment/operations.db'
    fulfillment_llm_enabled: bool = False
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = "INFO"
    cors_origins: list[str] = ["http://localhost:8501", "http://127.0.0.1:8501"]

    @field_validator("log_level", mode="before")
    @classmethod
    def normalize_log_level(cls, value: object) -> object:
        return value.upper() if isinstance(value, str) else value

    @field_validator("database_url", "workflow_db_url", "fulfillment_database_url")
    @classmethod
    def validate_sqlite_url(cls, value: str) -> str:
        if not value.startswith("sqlite:///") or not value.removeprefix("sqlite:///").strip():
            raise ValueError("Use a SQLite URL such as sqlite:///./data/beavers.db")
        return value

    @model_validator(mode='after')
    def isolated_fulfillment_path(self):
        from pathlib import Path
        from sqlalchemy.engine import make_url
        selected=Path(make_url(self.fulfillment_database_url).database).resolve()
        if any(selected==Path(make_url(url).database).resolve() for url in (self.database_url,self.workflow_db_url)):
            raise ValueError('Fulfillment storage must be separate from legacy storage')
        return self

    @field_validator("cors_origins")
    @classmethod
    def validate_origins(cls, values: list[str]) -> list[str]:
        from urllib.parse import urlsplit

        for value in values:
            parsed = urlsplit(value)
            if (
                parsed.scheme not in {"http", "https"}
                or not parsed.hostname
                or parsed.username is not None
                or parsed.password is not None
                or parsed.path
                or parsed.query
                or parsed.fragment
                or "*" in value
            ):
                raise ValueError("CORS origins must be explicit HTTP(S) origins without paths")
            try:
                parsed.port
            except ValueError as exc:
                raise ValueError("Invalid CORS origin port") from exc
        return values
