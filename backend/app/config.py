"""Configuration centralisée (variables d'environnement / fichier .env)."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

_ROOT_ENV = Path(__file__).resolve().parents[2] / ".env"


class Settings(BaseSettings):
    """Paramètres de l'application. Aucun secret n'est codé en dur."""

    model_config = SettingsConfigDict(env_file=(str(_ROOT_ENV), ".env"), extra="ignore")

    postgres_db: str = "datamind"
    postgres_user: str = "datamind_admin"
    postgres_password: str = ""
    postgres_host: str = "localhost"
    postgres_port: int = 5432

    readonly_user: str = "datamind_readonly"
    readonly_password: str = ""

    # Exécution des requêtes générées avec un rôle autorisé à écrire (INSERT, UPDATE, DELETE, DDL).
    allow_writes: bool = True
    writer_user: str = "datamind_writer"
    writer_password: str = ""

    llm_provider: str = "mock"
    llm_model: str = "claude-opus-5-5"
    llm_effort: str = "medium"
    llm_refusal_fallback: bool = True

    # Ollama (LLM_PROVIDER=ollama)
    ollama_base_url: str = "http://localhost:11434"
    ollama_model: str = "qwen2.5:7b"
    ollama_timeout_s: float = 180.0

    sql_statement_timeout_ms: int = 15000
    sql_max_rows: int = 1000
    llm_preview_rows: int = 50
    sql_max_retries: int = 3
    sensitive_columns: str = "email,telephone"
    cors_origins: str = "http://localhost:4200,http://localhost:8080"
    log_level: str = "INFO"

    def _url(self, user: str, password: str) -> str:
        return (
            f"postgresql+psycopg://{user}:{password}@{self.postgres_host}:"
            f"{self.postgres_port}/{self.postgres_db}"
        )

    @property
    def readonly_database_url(self) -> str:
        """URL du rôle en lecture seule utilisé par l'application."""
        return self._url(self.readonly_user, self.readonly_password)

    @property
    def writer_database_url(self) -> str:
        """URL du rôle autorisé à écrire."""
        return self._url(self.writer_user, self.writer_password)

    @property
    def admin_database_url(self) -> str:
        """URL du rôle administrateur (seed uniquement)."""
        return self._url(self.postgres_user, self.postgres_password)

    @property
    def sensitive_column_set(self) -> set[str]:
        return {c.strip().lower() for c in self.sensitive_columns.split(",") if c.strip()}

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]


@lru_cache
def get_settings() -> Settings:
    """Retourne l'instance unique des paramètres."""
    return Settings()
