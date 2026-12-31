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
    # Fill an empty demo with sample cases when the backend starts.
    demo_data: bool = False

    database_url: str = "postgresql+psycopg2://revenant:revenant@localhost:5432/revenant"
    redis_url: str = "redis://localhost:6379/0"

    # Encrypts customer data and seals the audit log. Required outside demo mode.
    # Losing it means losing that data; changing it makes old rows unreadable.
    data_key: str = ""

    session_hours: int = 8
    cookie_secure: bool | None = None  # None means "not in demo mode"

    razorpay_key_id: str = ""
    razorpay_key_secret: str = ""
    razorpay_webhook_secret: str = ""

    stripe_secret_key: str = ""
    stripe_webhook_secret: str = ""

    paypal_client_id: str = ""
    paypal_client_secret: str = ""
    paypal_webhook_id: str = ""
    paypal_base_url: str = "https://api-m.sandbox.paypal.com"

    # Where Stripe sends the customer after paying a recovery link.
    payment_return_url: str = "http://localhost:5173"

    resend_api_key: str = ""
    resend_from_email: str = "recovery@example.com"

    llm_api_key: str = ""
    llm_base_url: str = "https://aicredits.in/v1"
    llm_model: str = "gpt-4o-mini"

    tts_provider: str = "gtts"
    tts_api_key: str = ""

    # Safety Gate policy defaults (spec section 15 / FR-9, FR-19)
    approval_threshold_inr: int = 10000
    # Rupees per unit, used to apply INR limits to other currencies. Fixed
    # reference values, not live rates. No rate means a person must approve.
    inr_rates: dict[str, float] = {"USD": 90, "EUR": 100, "GBP": 115}
    max_contacts_per_case: int = 2
    max_contacts_per_customer_24h: int = 3
    contact_cooldown_minutes: int = 240  # between two messages to one customer
    quiet_hours_start: str = "22:00"
    quiet_hours_end: str = "08:00"
    # For customers whose phone number and currency do not say where they are.
    default_timezone: str = "Asia/Kolkata"
    default_link_expiry_hours: int = 24
    confidence_abstain_threshold: float = 0.40
    # The same limit for scores of the trained model, which are lower because
    # they are closer to the real chance. Chosen by evaluation/recovery_training.py.
    trained_abstain_threshold: float = 0.25
    confidence_auto_threshold: float = 0.75
    max_case_attempts: int = 3
    case_max_age_hours: int = 72

    # Queued work normally runs in the Celery worker. Without Celery, a thread
    # in the API process can do it. Demo mode always uses the thread, because
    # the simulated providers live in the API process. None means "only in demo
    # mode"; false turns the thread off even there.
    worker_in_app: bool | None = None
    reconciliation_window_days: int = 30
    # Webhooks processed at the same time in each API process. More would only
    # slow down the answers; the rest waits in the database.
    # None means 4, or 1 with SQLite, which has only one writer at a time.
    webhook_workers: int | None = None

    # JSON log lines for log tools. None means "not in demo mode".
    log_json: bool | None = None
    # Lets a Prometheus server read /monitoring/prometheus. Empty closes it.
    metrics_token: str = ""
    # A built console to serve on the same address as the API, for one container.
    console_dir: str = ""

    cors_origins: str = "http://localhost:5173,http://127.0.0.1:5173"

    def lowest_score_to_act(self, model_version: str | None) -> float:
        trained = (model_version or "").endswith("_synthetic")
        return self.trained_abstain_threshold if trained else self.confidence_abstain_threshold

    @property
    def approval_threshold_paise(self) -> int:
        return self.approval_threshold_inr * 100

    @property
    def webhooks_at_once(self) -> int:
        return self.webhook_workers or (1 if self.database_url.startswith("sqlite") else 4)

    @property
    def logs_json(self) -> bool:
        return not self.demo_mode if self.log_json is None else self.log_json

    @property
    def uses_secure_cookie(self) -> bool:
        return not self.demo_mode if self.cookie_secure is None else self.cookie_secure

    @property
    def runs_worker_in_app(self) -> bool:
        return self.demo_mode if self.worker_in_app is None else self.worker_in_app

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()
