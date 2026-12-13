"""
This is where all the settings sit. They are read once from the environment and the .env file.
"""
import os
from dataclasses import dataclass, field
from pathlib import Path

#CONSTANT CONFIG
ROOT = Path(__file__).resolve().parents[2]


def _load_dotenv(path:Path):
    # Reads KEY=VALUE lines into os.environ without overriding real environment variables.
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        value = value.strip().strip('"').strip("'")
        os.environ.setdefault(key.strip(), value)


def _path(name:str, default:Path):
    # Relative paths in .env are relative to the project folder, wherever the command is run from.
    v = os.environ.get(name)
    if not v:
        return default
    p = Path(v)
    return p if p.is_absolute() else (ROOT / p).resolve()


def _int(name:str, default:int):
    return int(os.environ.get(name, default))


def _float(name:str, default:float):
    return float(os.environ.get(name, default))


def _bool(name:str, default:bool):
    return os.environ.get(name, str(default)).strip().lower() in ("1", "true", "yes", "on")


@dataclass
class Settings:
    # Where the course material lives (the folder that holds exports/ and company_files/).
    source_dir: Path = field(default_factory=lambda: _path("SOURCE_DIR", ROOT.parent / "Capstone2_student"))
    # Where this tool writes its own data (database, vault, index, OCR cache). Never committed.
    data_dir: Path = field(default_factory=lambda: _path("DATA_DIR", ROOT / "data"))
    log_dir: Path = field(default_factory=lambda: _path("LOG_DIR", ROOT / "data" / "logs"))
    today: str = field(default_factory=lambda: os.environ.get("SCENARIO_TODAY", "2026-11-20"))

    # Model settings. LLM_PROVIDER=openai uses the OpenAI API; LLM_PROVIDER=offline uses templates only.
    llm_provider: str = field(default_factory=lambda: os.environ.get("LLM_PROVIDER", "openai"))
    openai_api_key: str = field(default_factory=lambda: os.environ.get("OPENAI_API_KEY", ""))
    openai_base_url: str = field(default_factory=lambda: os.environ.get("OPENAI_BASE_URL", ""))
    llm_model: str = field(default_factory=lambda: os.environ.get("LLM_MODEL", "gpt-6-luna"))
    llm_fallback_model: str = field(default_factory=lambda: os.environ.get("LLM_FALLBACK_MODEL", "gpt-4.1-mini"))
    embed_provider: str = field(default_factory=lambda: os.environ.get("EMBED_PROVIDER", "openai"))
    embed_model: str = field(default_factory=lambda: os.environ.get("EMBED_MODEL", "text-embedding-3-small"))
    llm_reasoning_effort: str = field(default_factory=lambda: os.environ.get("LLM_REASONING_EFFORT", "low"))
    llm_timeout_s: float = field(default_factory=lambda: _float("LLM_TIMEOUT_SECONDS", 40))
    llm_max_retries: int = field(default_factory=lambda: _int("LLM_MAX_RETRIES", 2))
    llm_max_concurrency: int = field(default_factory=lambda: _int("LLM_MAX_CONCURRENCY", 4))
    llm_breaker_failures: int = field(default_factory=lambda: _int("LLM_BREAKER_FAILURES", 5))
    llm_breaker_cooldown_s: int = field(default_factory=lambda: _int("LLM_BREAKER_COOLDOWN_SECONDS", 60))

    # OCR settings. OCR_ENGINE=auto uses Tesseract when installed, otherwise RapidOCR.
    ocr_engine: str = field(default_factory=lambda: os.environ.get("OCR_ENGINE", "auto"))
    tesseract_cmd: str = field(default_factory=lambda: os.environ.get("TESSERACT_CMD", ""))

    # Web app settings.
    host: str = field(default_factory=lambda: os.environ.get("APP_HOST", "127.0.0.1"))
    port: int = field(default_factory=lambda: _int("APP_PORT", 8000))
    public_base_url: str = field(default_factory=lambda: os.environ.get("PUBLIC_BASE_URL", "http://127.0.0.1:8000"))
    session_secret: str = field(default_factory=lambda: os.environ.get("SESSION_SECRET", ""))
    vault_key: str = field(default_factory=lambda: os.environ.get("VAULT_KEY", ""))
    session_minutes: int = field(default_factory=lambda: _int("SESSION_MINUTES", 480))

    # Telegram settings. TELEGRAM_API_BASE points at Telegram or at the simulator.
    telegram_api_base: str = field(default_factory=lambda: os.environ.get("TELEGRAM_API_BASE", "http://127.0.0.1:8082"))
    telegram_bot_token: str = field(default_factory=lambda: os.environ.get("TELEGRAM_BOT_TOKEN", ""))
    telegram_enabled: bool = field(default_factory=lambda: _bool("TELEGRAM_ENABLED", True))
    telegram_poll_seconds: float = field(default_factory=lambda: _float("TELEGRAM_POLL_SECONDS", 2))
    chat_rate_limit_per_min: int = field(default_factory=lambda: _int("CHAT_RATE_LIMIT_PER_MINUTE", 6))

    # Reminder email settings.
    review_reminder_minutes: int = field(default_factory=lambda: _int("REVIEW_REMINDER_MINUTES", 120))
    # staff screens show tokens instead of real names, for screenshots and demo videos
    screen_masked: bool = field(default_factory=lambda: _bool("SCREEN_MASKED", False))
    reminder_check_seconds: int = field(default_factory=lambda: _int("REMINDER_CHECK_SECONDS", 30))
    smtp_host: str = field(default_factory=lambda: os.environ.get("SMTP_HOST", "127.0.0.1"))
    smtp_port: int = field(default_factory=lambda: _int("SMTP_PORT", 1026))
    smtp_from: str = field(default_factory=lambda: os.environ.get("SMTP_FROM", "freight-assistant@selatbestari.example"))
    smtp_user: str = field(default_factory=lambda: os.environ.get("SMTP_USER", ""))
    smtp_password: str = field(default_factory=lambda: os.environ.get("SMTP_PASSWORD", ""))
    smtp_starttls: bool = field(default_factory=lambda: _bool("SMTP_STARTTLS", False))

    # Queue and load settings.
    worker_threads: int = field(default_factory=lambda: _int("WORKER_THREADS", 3))
    job_max_attempts: int = field(default_factory=lambda: _int("JOB_MAX_ATTEMPTS", 4))
    log_retention_days: int = field(default_factory=lambda: _int("LOG_RETENTION_DAYS", 90))
    ticket_retention_days: int = field(default_factory=lambda: _int("TICKET_RETENTION_DAYS", 365))

    @property
    def exports_dir(self):
        return self.source_dir / "exports"

    @property
    def company_dir(self):
        return self.source_dir / "company_files"

    @property
    def db_path(self):
        return self.data_dir / "app.sqlite"

    @property
    def vault_path(self):
        return self.data_dir / "vault.sqlite"

    @property
    def llm_enabled(self):
        return self.llm_provider == "openai" and bool(self.openai_api_key)

    @property
    def embed_enabled(self):
        return self.embed_provider == "openai" and bool(self.openai_api_key)


_settings: Settings | None = None


def get_settings():
    global _settings
    if _settings is None:
        _load_dotenv(ROOT / ".env")
        _settings = Settings()
        _settings.data_dir.mkdir(parents=True, exist_ok=True)
        _settings.log_dir.mkdir(parents=True, exist_ok=True)
    return _settings


def reset_settings():
    # Used by tests to re-read the environment.
    global _settings
    _settings = None
