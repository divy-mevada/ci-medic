from typing import Optional
from pydantic_settings import BaseSettings, SettingsConfigDict
from pydantic import Field


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore"
    )

    # Environment
    ENV: str = "development"
    LOG_LEVEL: str = "INFO"
    LOG_FORMAT: str = ""  # "json", "text", or blank (auto: text in dev, json in prod)

    # LLM Settings (supports: groq, gemini, openrouter, openai_compatible, anthropic)
    LLM_PROVIDER: str = "groq"
    LLM_API_KEY: str = ""
    LLM_BASE_URL: str = ""
    LLM_MODEL: str = ""
    # Cost-aware role overrides (optional; falls back to LLM_MODEL if blank)
    LLM_TRIAGE_MODEL: str = ""
    LLM_INVESTIGATOR_MODEL: str = ""
    LLM_FIXER_MODEL: str = ""

    ANTHROPIC_API_KEY: str = Field(default="", description="Anthropic API key (optional)")
    TRIAGE_MODEL: str = "claude-3-5-haiku-20241022"
    INVESTIGATOR_MODEL: str = "claude-3-5-sonnet-20241022"
    FIXER_MODEL: str = "claude-3-5-sonnet-20241022"

    # GitHub
    GITHUB_TOKEN: str = ""
    GITHUB_WEBHOOK_SECRET: str = ""
    BOT_BRANCH_PREFIX: str = "ci-medic/fix-"

    # Redis & Worker Guardrails
    REDIS_URL: str = "redis://localhost:6379/0"
    DEDUPE_TTL_SECONDS: int = 3600
    REPO_COOLDOWN_SECONDS: int = 60
    STATUS_TTL_SECONDS: int = 86400

    # Docker Sandbox
    SANDBOX_IMAGE: str = "ci-medic-sandbox:local"
    SANDBOX_USER: Optional[str] = "sandboxuser"
    SANDBOX_TIMEOUT_SECONDS: int = 60
    SANDBOX_MEMORY_LIMIT: str = "512m"
    SANDBOX_CPU_LIMIT: float = 1.0
    SANDBOX_USE_ARCHIVE: bool = False


settings = Settings()
