"""Config loading: `.env` for secrets, YAML for tunables, hot-reload for YAML.

Secrets (DSNs, tokens, keys) come from env via pydantic-settings.
Operational tunables (filters, sources, model) live in YAML and hot-reload
through `watchfiles` so the editor can tweak stop-words without a restart.
"""

from __future__ import annotations

import asyncio
import os
import threading
from pathlib import Path
from typing import Any, Callable

import structlog
import yaml
from pydantic import BaseModel, Field
from pydantic_settings import BaseSettings, SettingsConfigDict

log = structlog.get_logger(__name__)

# Repo-relative config dir (dev / source checkout).
_REPO_CONFIG_DIR = Path(__file__).resolve().parents[2] / "config"
# In a container the package is pip-installed into site-packages, so the
# repo-relative path above does NOT point at the mounted config. Compose mounts
# the config at /app/config; prefer that when present, and let CT_CONFIG_DIR
# override either way.
_CONTAINER_CONFIG_DIR = Path("/app/config")


def _default_config_dir() -> Path:
    env = os.getenv("CT_CONFIG_DIR")
    if env:
        return Path(env)
    if _CONTAINER_CONFIG_DIR.is_dir():
        return _CONTAINER_CONFIG_DIR
    return _REPO_CONFIG_DIR


CONFIG_DIR = _default_config_dir()


class Settings(BaseSettings):
    """Secrets and infra endpoints from `.env` / environment."""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    # Postgres
    postgres_dsn: str = "postgresql://china:china@localhost:5432/china_today"
    # Redis
    redis_url: str = "redis://localhost:6379/0"

    # Telegram collector (Telethon)
    telegram_api_id: int = 0
    telegram_api_hash: str = ""
    telegram_session: str = "china_today"

    # Publisher bot (aiogram)
    bot_token: str = ""
    editor_chat_id: int = 0

    # RSS collector
    rss_poll_seconds: int = 300     # how often to re-poll each feed

    # Twitter/X collector (twscrape — sessions pool with per-account proxies)
    twitter_poll_seconds: int = 300
    twitter_limit: int = 20         # max tweets fetched per source per poll
    twitter_accounts_db: str = "accounts.db"  # twscrape sqlite pool (pre-seeded via CLI)

    # LLM
    llamacpp_url: str = "http://localhost:8080"
    anthropic_api_key: str = ""

    # feature flags
    escalation_enabled: bool = False

    config_dir: Path = Field(default_factory=_default_config_dir)


# ---- YAML schemas -------------------------------------------------------


class FiltersConfig(BaseModel):
    blacklist: list[str] = Field(default_factory=list)
    whitelist: list[str] = Field(default_factory=list)
    min_words: int = 5
    min_words_with_media: int = 0


class SourceEntry(BaseModel):
    name: str
    type: str                    # telegram | twitter | rss
    ref: str                     # @channel / handle / feed url
    enabled: bool = True


class SourcesConfig(BaseModel):
    sources: list[SourceEntry] = Field(default_factory=list)


class LLMConfig(BaseModel):
    provider: str = "local_llamacpp"      # local_llamacpp | anthropic_api
    model: str = "qwen2.5-1.5b-instruct-q4_k_m.gguf"
    n_threads: int = 4
    n_ctx: int = 4096
    temperature: float = 0.2
    max_tokens: int = 512
    # escalation
    escalation_model: str = "claude-haiku-4-5-20251001"
    escalation_score_margin: int = 1     # scores within margin of threshold escalate
    relevance_threshold: int = 3         # importance_score >= this -> publish


# ---- Hot-reloading YAML store ------------------------------------------


class ConfigStore:
    """Holds parsed YAML config, reloaded on file change via watchfiles.

    Read the current value through the properties; they are swapped
    atomically by the watcher task. Callers should not cache the object
    across awaits if they need the freshest version.
    """

    def __init__(self, settings: Settings) -> None:
        self._dir = settings.config_dir
        self._lock = threading.Lock()
        self.filters = FiltersConfig()
        self.sources = SourcesConfig()
        self.llm = LLMConfig()
        self.reload_all()

    def _read(self, name: str) -> dict[str, Any]:
        path = self._dir / name
        if not path.exists():
            log.warning("config.missing", file=str(path))
            return {}
        with path.open("r", encoding="utf-8") as fh:
            return yaml.safe_load(fh) or {}

    def reload_all(self) -> None:
        with self._lock:
            self.filters = FiltersConfig(**self._read("filters.yaml"))
            self.sources = SourcesConfig(**self._read("sources.yaml"))
            self.llm = LLMConfig(**self._read("llm.yaml"))
        log.info(
            "config.loaded",
            blacklist=len(self.filters.blacklist),
            whitelist=len(self.filters.whitelist),
            sources=len(self.sources.sources),
            provider=self.llm.provider,
        )

    async def watch(self, on_reload: Callable[[], None] | None = None) -> None:
        """Background task: reload YAML whenever a config file changes."""
        from watchfiles import awatch

        async for _changes in awatch(self._dir):
            try:
                self.reload_all()
                if on_reload:
                    on_reload()
            except Exception:  # noqa: BLE001 — never let a bad edit kill the watcher
                log.exception("config.reload_failed")


_settings: Settings | None = None


def get_settings() -> Settings:
    global _settings
    if _settings is None:
        _settings = Settings()
    return _settings
