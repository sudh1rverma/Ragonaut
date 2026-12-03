"""Central configuration. Every value can be overridden with an environment variable
or a `.env` file in the project root (see .env.example)."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent

try:  # optional dependency
    from dotenv import load_dotenv

    load_dotenv(ROOT / ".env")
except Exception:  # pragma: no cover
    pass


def _env(name: str, default: str) -> str:
    v = os.getenv(name)
    return default if v is None or v.strip() == "" else v.strip()


def _bool(name: str, default: bool) -> bool:
    return _env(name, str(default)).lower() in {"1", "true", "yes", "on"}


@dataclass
class Settings:
    # ---------- paths ----------
    data_dir: Path = field(default_factory=lambda: Path(_env("DATA_DIR", str(ROOT / "data" / "mwi_dataset-main"))))
    index_dir: Path = field(default_factory=lambda: Path(_env("INDEX_DIR", str(ROOT / "index"))))

    # ---------- embeddings ----------
    # backend: auto | sentence-transformers | fastembed | tfidf
    embed_backend: str = field(default_factory=lambda: _env("EMBED_BACKEND", "auto"))
    embed_model: str = field(default_factory=lambda: _env("EMBED_MODEL", "BAAI/bge-small-en-v1.5"))
    embed_batch_size: int = field(default_factory=lambda: int(_env("EMBED_BATCH_SIZE", "64")))

    # ---------- reranker ----------
    use_reranker: bool = field(default_factory=lambda: _bool("USE_RERANKER", True))
    reranker_model: str = field(default_factory=lambda: _env("RERANKER_MODEL", "BAAI/bge-reranker-base"))
    rerank_candidates: int = field(default_factory=lambda: int(_env("RERANK_CANDIDATES", "40")))

    # ---------- retrieval ----------
    top_k: int = field(default_factory=lambda: int(_env("TOP_K", "8")))
    rrf_k: int = field(default_factory=lambda: int(_env("RRF_K", "60")))
    log_window: int = field(default_factory=lambda: int(_env("LOG_WINDOW", "6")))

    # ---------- LLM ----------
    # provider: anthropic | openai  (openai = any OpenAI-compatible endpoint: OpenAI, Ollama, vLLM, LM Studio, Groq...)
    llm_provider: str = field(default_factory=lambda: _env("LLM_PROVIDER", "openai"))
    llm_model: str = field(default_factory=lambda: _env("LLM_MODEL", "gemini-3.5-flash-lite"))
    openai_base_url: str = field(default_factory=lambda: _env("OPENAI_BASE_URL", "https://generativelanguage.googleapis.com/v1beta/openai/"))
    openai_api_key: str = field(default_factory=lambda: _env("OPENAI_API_KEY", "ollama"))
    llm_temperature: float = field(default_factory=lambda: float(_env("LLM_TEMPERATURE", "0")))
    llm_max_tokens: int = field(default_factory=lambda: int(_env("LLM_MAX_TOKENS", "4096")))

    # ---------- agent ----------
    agent_mode: bool = field(default_factory=lambda: _bool("AGENT_MODE", True))
    max_agent_steps: int = field(default_factory=lambda: int(_env("MAX_AGENT_STEPS", "8")))
    tool_result_chars: int = field(default_factory=lambda: int(_env("TOOL_RESULT_CHARS", "9000")))
    sql_row_limit: int = field(default_factory=lambda: int(_env("SQL_ROW_LIMIT", "200")))

    @property
    def db_path(self) -> Path:
        return self.data_dir / "database" / "mwi_enterprise.db"

    @property
    def query_db_path(self) -> Path:
        """Read-only SQLite file built at ingest time: all original tables + parsed log tables."""
        return self.index_dir / "query.db"


def get_settings(**overrides) -> Settings:
    s = Settings()
    for k, v in overrides.items():
        if v is not None and hasattr(s, k):
            setattr(s, k, v)
    return s
