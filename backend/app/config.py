from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict

REPO_ROOT = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=REPO_ROOT / ".env", extra="ignore")

    database_url: str = f"sqlite:///{REPO_ROOT / 'backend' / 'coursecompass.db'}"
    data_dir: Path = REPO_ROOT / "data"
    snapshot: str | None = None  # defaults to the newest folder in data/snapshots
    current_term: str = "FA26"

    # the advisor's model: openai, anthropic, or scripted (a stand-in for tests)
    advisor_provider: Literal["openai", "anthropic", "scripted"] = "openai"
    openai_api_key: str | None = None
    # for anthropic; without it the SDK reads ANTHROPIC_API_KEY or an `ant auth login`
    anthropic_api_key: str | None = None
    advisor_model: str = ""  # empty: the provider's default below
    advisor_effort: str = "medium"
    max_tool_calls: int = 8

    static_dir: Path = REPO_ROOT / "web" / "dist"
    cors_origins: list[str] = ["http://localhost:5173"]

    @property
    def model(self) -> str:
        return self.advisor_model or DEFAULT_MODEL[self.advisor_provider]


DEFAULT_MODEL = {"openai": "gpt-5.6-terra", "anthropic": "claude-opus-5-5", "scripted": "scripted"}


@lru_cache
def get_settings() -> Settings:
    return Settings()
