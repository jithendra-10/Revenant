"""Central application configuration, sourced from environment variables.

Every setting a merchant/operator can tune lives here. Nothing here is
secret-safe to log; callers must avoid dumping `Settings` objects verbatim.
"""
from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    app_env: str = "development"
    demo_mode: bool = True

    database_url: str = "postgresql+psycopg2://revenant:revenant@localhost:5432/revenant"
    redis_url: str = "redis://localhost:6379/0"

    razorpay_key_id: str = ""
    razorpay_key_secret: str = ""
    razorpay_webhook_secret: str = ""

    resend_api_key: str = ""
    resend_from_email: str = "recovery@example.com"

    llm_api_key: str = ""
    llm_base_url: str = "https://aicredits.in/v1"
    llm_model: str = "gpt-4o-mini"

    tts_provider: str = "gtts"
    tts_api_key: str = ""

    # Safety Gate policy defaults (spec section 15 / FR-9, FR-19)
    approval_threshold_inr: int = 10000
    max_contacts_per_case: int = 2
    max_contacts_per_customer_24h: int = 3
    quiet_hours_start: str = "22:00"
    quiet_hours_end: str = "08:00"
    default_link_expiry_hours: int = 24
    confidence_abstain_threshold: float = 0.40
    confidence_auto_threshold: float = 0.75
    max_case_attempts: int = 3
    case_max_age_hours: int = 72

    cors_origins: str = "http://localhost:5173,http://127.0.0.1:5173"

    @property
    def approval_threshold_paise(self) -> int:
        return self.approval_threshold_inr * 100

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()
