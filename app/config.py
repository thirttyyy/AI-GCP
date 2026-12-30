"""Local demo settings. Nothing is sent to a model unless it is explicitly configured."""
from __future__ import annotations

import secrets
from functools import lru_cache
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=str(ROOT / ".env"), env_file_encoding="utf-8", extra="ignore",
        hide_input_in_errors=True,
    )

    site_name: str = "AI-GCP 工作台"
    secret_key: str = Field(default="", repr=False, exclude=True)
    timezone: str = "Asia/Shanghai"
    demo_identity_switch: bool = True  # Role switching is not authentication.
    permission_mode: Literal["readonly", "plan", "confirm"] = "confirm"

    database_url: str = Field(default="sqlite:///data/aigcp.db", repr=False, exclude=True)
    seed_dir: str = "examples/seed"
    auto_seed: bool = True
    seed_anchor: str = "2026-11-02"
    seed_shift_to_today: bool = True
    upload_dir: str = "data/uploads"
    cases_dir: str = "examples/cases"

    llm_base_url: str = Field(default="", repr=False, exclude=True)
    llm_api_key: str = Field(default="", repr=False, exclude=True)
    llm_review_model: str = ""
    llm_extract_model: str = ""
    llm_fallback_model: str = ""
    llm_timeout: float = Field(default=300.0, gt=0)
    llm_max_concurrency: int = Field(default=1, ge=1)
    llm_reasoning_effort: str = ""
    llm_reasoning_headroom: int = 12000
    llm_send_thinking: bool = False
    llm_endpoint_label: str = ""
    llm_cache: Literal["on", "off"] = "off"
    jobs_inline: bool = False

    @field_validator("secret_key")
    @classmethod
    def signing_key(cls, value: str) -> str:
        # Keep .env.example usable without embedding a shared signing secret.
        return value.strip() or secrets.token_urlsafe(32)

    @field_validator("llm_base_url")
    @classmethod
    def endpoint_url(cls, value: str) -> str:
        value = value.strip()
        if value:
            parts = urlsplit(value)
            if (parts.scheme not in ("http", "https") or not parts.hostname
                    or parts.username is not None or parts.query or parts.fragment):
                raise ValueError("LLM_BASE_URL must be an HTTP(S) URL without credentials, query or fragment")
        return value

    @property
    def llm_configured(self) -> bool:
        return bool(self.llm_base_url and self.llm_api_key.strip() and self.llm_review_model.strip())

    def resolve(self, path: str) -> Path:
        p = Path(path)
        return p if p.is_absolute() else ROOT / p


@lru_cache
def get_settings() -> Settings:
    return Settings()
