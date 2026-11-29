"""Application settings, loaded from environment variables or a .env file."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    # GitHub App
    github_app_id: str = ""
    github_private_key: str = Field(
        default="",
        description="PEM contents of the GitHub App private key. Literal \\n sequences are accepted.",
    )
    github_private_key_path: str = ""
    github_webhook_secret: str = ""
    github_api_url: str = "https://api.github.com"
    github_app_slug: str = Field(default="", description="Used to build the install link on the dashboard.")

    # Language models (both have free tiers; neither needs a card)
    llm_provider_order: str = "gemini,groq"
    gemini_api_key: str = ""
    gemini_model: str = "gemini-flash-latest"
    groq_api_key: str = ""
    groq_model: str = "openai/gpt-oss-120b"
    llm_timeout_seconds: float = 60.0

    # Review behaviour
    max_files_per_review: int = 40
    max_chars_per_batch: int = 24_000
    max_comments_per_review: int = 25
    review_trigger_command: str = "/margin review"

    # Storage and the public playground
    database_path: str = "data/margin.db"
    playground_enabled: bool = True
    playground_max_chars: int = 20_000
    playground_requests_per_hour: int = 12

    public_repo_url: str = "https://github.com/gideonswer/ai-code-reviewer"

    # Author credit shown on every page
    author_name: str = "Gideon Zion Swer"
    author_linkedin: str = "https://www.linkedin.com/in/gideon-zion-swer-89a84a292/"
    author_github: str = "https://github.com/gideonswer"
    public_base_url: str = Field(default="", description="Where this service is reachable, for links back from GitHub.")

    @property
    def private_key_pem(self) -> str:
        if self.github_private_key:
            return self.github_private_key.replace("\\n", "\n").strip() + "\n"
        if self.github_private_key_path and Path(self.github_private_key_path).exists():
            return Path(self.github_private_key_path).read_text()
        return ""

    @property
    def github_configured(self) -> bool:
        return bool(self.github_app_id and self.private_key_pem and self.github_webhook_secret)

    @property
    def providers(self) -> list[str]:
        return [p.strip().lower() for p in self.llm_provider_order.split(",") if p.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()
