"""Application configuration."""

from __future__ import annotations

from pathlib import Path
from typing import List, Literal

from dotenv import load_dotenv
from pydantic import Field, field_validator
from pydantic_settings import BaseSettings

APP_DIR = Path(__file__).resolve().parent
BACKEND_DIR = APP_DIR.parent
PROJECT_ROOT = BACKEND_DIR.parent
DEFAULT_DB_PATH = (BACKEND_DIR / "trip_planner.db").resolve()
DEFAULT_UPLOAD_DIR = (BACKEND_DIR / "uploads").resolve()


def _load_env_files() -> None:
    env_candidates = [
        PROJECT_ROOT / ".env",
        BACKEND_DIR / ".env",
    ]
    for env_path in env_candidates:
        if env_path.exists():
            load_dotenv(env_path, override=False)


_load_env_files()


class Settings(BaseSettings):
    """Runtime settings."""

    app_name: str = "TripWeaver"
    app_version: str = "2.0.0"
    debug: bool = False

    host: str = "0.0.0.0"
    port: int = 8000

    cors_origins: str = (
        "http://localhost:5173,"
        "http://localhost:3000,"
        "http://127.0.0.1:5173,"
        "http://127.0.0.1:3000"
    )

    amap_api_key: str = ""
    amap_http_timeout: float = 10.0
    amap_requests_per_second: float = Field(default=2.0, gt=0, le=100)
    amap_rate_scope: str = ""
    poi_query_budget: int = Field(default=12, ge=1, le=100)
    amap_http_budget: int = Field(default=40, ge=1, le=300)

    openai_api_key: str = ""
    openai_base_url: str = "https://api.openai.com/v1"
    jwt_secret_key: str = "dev-secret-key-change-me-before-production-1234567890"
    jwt_algorithm: str = "HS256"
    jwt_access_token_expire_minutes: int = 60 * 24 * 7
    developer_email_whitelist: str = ""

    database_url: str = f"sqlite:///{DEFAULT_DB_PATH.as_posix()}"
    redis_url: str = "redis://localhost:6379/0"
    agent_model: str | None = None
    # One-day base, with explicit additions instead of the same cap for every trip.
    model_token_budget: int = Field(default=180000, ge=1000, le=1000000)
    model_additional_day_budget: int = Field(default=60000, ge=0)
    model_constraint_budget: int = Field(default=3000, ge=0)
    model_max_token_budget: int = Field(default=1000000, ge=1000, le=10000000)
    model_phase_borrowing: bool = True
    model_discovery_budget: int = Field(default=25000, ge=1000)
    model_assessment_budget: int = Field(default=14000, ge=1000)
    model_research_correction_budget: int = Field(default=8000, ge=1000)
    model_verification_budget: int = Field(default=40000, ge=1000)
    model_verification_reserve: int = Field(default=16000, ge=1000)
    model_planning_budget: int = Field(default=50000, ge=1000)
    model_repair_budget: int = Field(default=30000, ge=1000)
    model_final_reserve: int = Field(default=32000, ge=1000)
    model_manager_reserve: int = Field(default=12000, ge=1000)
    model_manager_output_tokens: int = Field(default=12000, ge=512, le=64000)
    model_manager_closing_output_tokens: int = Field(default=6000, ge=512, le=32000)
    model_tool_output_tokens: int = Field(default=8000, ge=512, le=32000)
    model_assessment_output_tokens: int = Field(default=12000, ge=1024, le=32000)
    model_planning_output_tokens: int = Field(default=32000, ge=1024, le=64000)
    model_planning_final_output_tokens: int = Field(default=24000, ge=1024, le=64000)
    model_repair_output_tokens: int = Field(default=24000, ge=1024, le=64000)
    model_research_correction_output_tokens: int = Field(default=6000, ge=1024, le=32000)
    model_manager_reasoning_effort: Literal["none", "low", "high", "max"] = "high"
    model_manager_closing_reasoning_effort: Literal["none", "low", "high", "max"] = "low"
    model_tool_reasoning_effort: Literal["none", "low", "high", "max"] = "high"
    # Selection reasoning happens during discovery; final assessment serializes it.
    model_assessment_reasoning_effort: Literal["none", "low", "high", "max"] = "low"
    model_planning_final_reasoning_effort: Literal["none", "low", "high", "max"] = "high"
    model_fact_review_reasoning_effort: Literal["none", "low", "high", "max"] = "low"
    model_research_correction_reasoning_effort: Literal["none", "low", "high", "max"] = "low"
    model_repair_reasoning_effort: Literal["none", "low", "high", "max"] = "high"
    model_planning_reasoning_effort: Literal["none", "low", "high", "max"] = "high"
    enable_quality_rewrite: bool = False
    # Zero disables wall-clock termination; call/token limits remain independent.
    run_timeout_seconds: float = Field(default=0, ge=0, allow_inf_nan=False)
    research_timeout_seconds: float = Field(default=0, ge=0, allow_inf_nan=False)
    research_assessment_timeout_seconds: float = Field(default=0, ge=0, allow_inf_nan=False)
    planning_final_timeout_seconds: float = Field(default=0, ge=0, allow_inf_nan=False)
    verified_source_domains: str = ""
    web_search_provider: Literal["auto", "aliyun_iqs", "tavily"] = "auto"
    aliyun_iqs_api_key: str = ""
    aliyun_iqs_base_url: str = "https://cloud-iqs.aliyuncs.com"
    aliyun_iqs_engine_type: str = "CNAuto"
    aliyun_iqs_readpage_mode: Literal["basic", "scrape", "basic_then_scrape"] = "basic_then_scrape"
    aliyun_iqs_timeout_seconds: float = Field(default=15, gt=0, le=60)
    tavily_api_key: str = ""
    tavily_timeout_seconds: float = Field(default=12, gt=0, le=60)
    tavily_search_depth: Literal["basic", "advanced"] = "basic"
    tavily_max_results: int = Field(default=5, ge=1, le=20)
    tavily_call_budget: int = Field(default=8, ge=1, le=100)
    tavily_extract_reserve: int = Field(default=2, ge=0, le=20)
    tavily_max_content_chars: int = Field(default=12000, ge=100, le=60000)
    tavily_max_content_bytes: int = Field(default=48000, ge=100, le=240000)
    tavily_max_response_bytes: int = Field(default=512000, ge=1000, le=2000000)
    tavily_max_queries: int = Field(default=3, ge=1, le=6)
    tavily_max_extract_urls: int = Field(default=3, ge=1, le=20)
    auto_trust_government_sources: bool = True
    upload_dir: str = str(DEFAULT_UPLOAD_DIR)

    log_level: str = "INFO"

    def resolved_web_search_provider(self) -> Literal["aliyun_iqs", "tavily"] | None:
        if self.web_search_provider == "aliyun_iqs":
            return "aliyun_iqs" if self.aliyun_iqs_api_key.strip() else None
        if self.web_search_provider == "tavily":
            return "tavily" if self.tavily_api_key.strip() else None
        if self.aliyun_iqs_api_key.strip():
            return "aliyun_iqs"
        if self.tavily_api_key.strip():
            return "tavily"
        return None

    def has_web_search_provider(self) -> bool:
        return self.resolved_web_search_provider() is not None

    class Config:
        case_sensitive = False
        extra = "ignore"

    @field_validator("debug", mode="before")
    @classmethod
    def parse_debug_value(cls, value: object) -> object:
        """Accept common environment-style debug flags."""
        if isinstance(value, str):
            normalized = value.strip().lower()
            if normalized in {"1", "true", "yes", "on", "debug"}:
                return True
            if normalized in {"0", "false", "no", "off", "release", "prod", "production"}:
                return False
        return value

    def get_cors_origins_list(self) -> List[str]:
        return [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]

    def get_developer_email_whitelist_list(self) -> List[str]:
        return [email.strip().lower() for email in self.developer_email_whitelist.split(",") if email.strip()]


settings = Settings()


def get_settings() -> Settings:
    return settings
