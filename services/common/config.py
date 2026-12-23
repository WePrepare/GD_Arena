"""Application settings.

Everything defaults to localhost. This project is never deployed — see the
"Deployment — LOCAL ONLY" section of claude.md.

Purpose:    one typed object (`settings`) holding every tunable of the backend,
            read from environment variables or the repo's `.env`.
Why needed: ports, secrets, provider choices (LLM, speech, storage) and scoring
            knobs must change per machine without editing code; centralising
            them also means a typo in a variable name fails once, here.
Contains:
    REPO_ROOT      - repo path, used to find `.env`.
    Settings       - the typed settings model (database, Redis, LiveKit, MinIO,
                     speech, LLM, platform bridge, evaluation engine/strategy).
      .sqlalchemy_url   - builds the DB URL (Postgres, or the SQLite override
                          the tests use).
      .allowed_origins  - CORS origins for the browser app.
    get_settings   - builds Settings once (cached) so `.env` is read one time.
    settings       - the shared singleton everyone imports.
Used by:    nearly every package: ai_platform, auth, common (contracts, db,
            redis_client, security, storage), evaluation, llm, practice,
            realtime, session, speech, main, simulation, migrations/env,
            scripts/simulate_gd and many tests.
Depends on: nothing inside the project (pydantic-settings only).
"""

from functools import lru_cache  # cache the Settings instance so .env is read once
from pathlib import Path  # locate the repo root and the .env file
from typing import ClassVar

from pydantic import Field, model_validator  # default factories, and the secrets check
from pydantic_settings import BaseSettings, SettingsConfigDict  # typed env-backed settings

# Repo root: this file is services/common/config.py, so two levels up.
REPO_ROOT = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    """Every tunable of the app, read from environment variables or the repo's .env."""

    model_config = SettingsConfigDict(
        env_file=REPO_ROOT / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    #: Secrets whose shipped defaults are public (they are in this file). Outside
    #: APP_ENV=local each must be set, or the app refuses to start (Deployment_Analysis
    #: readiness scan, high: anyone could sign a session JWT or a LiveKit token).
    DEFAULTED_SECRETS: ClassVar[tuple[str, ...]] = (
        "jwt_secret",
        "livekit_api_secret",
        "postgres_password",
        "minio_root_password",
    )

    app_env: str = "local"
    log_level: str = "INFO"
    api_host: str = "127.0.0.1"
    # PORTS.txt: M14 is API 8114, web 5214, on its own and on the platform alike.
    # 8000 is the platform gateway's, and 3000 is on PORTS.txt's do-not-use list.
    api_port: int = 8114
    frontend_origin: str = "http://localhost:5214"

    # bcrypt work factor. 12 is the production-grade default; the test suite
    # drops it so a run that registers dozens of users stays fast.
    bcrypt_rounds: int = 12

    jwt_secret: str = "dev-only-insecure-secret-change-me"
    jwt_algorithm: str = "HS256"
    access_token_ttl_minutes: int = 30
    refresh_token_ttl_days: int = 14
    password_reset_ttl_minutes: int = 30

    postgres_user: str = "gd"
    postgres_password: str = "gd_dev_password"
    postgres_db: str = "gd"
    postgres_host: str = "localhost"
    postgres_port: int = 5432

    # Set directly to override the assembled Postgres URL (the test suite points
    # this at in-memory SQLite so it runs without Docker).
    database_url: str | None = None

    redis_url: str = "redis://localhost:6379/0"

    livekit_url: str = "ws://localhost:7880"
    livekit_api_key: str = "devkey"
    livekit_api_secret: str = "devsecret_local_only_change_never_shipped"

    minio_endpoint: str = "http://localhost:9000"
    minio_root_user: str = "gd_minio"
    minio_root_password: str = "gd_minio_dev_password"
    minio_bucket: str = "gd-recordings"
    # "minio" once the container is up; "filesystem" keeps everything on local
    # disk so the pipeline runs with nothing else started.
    object_store: str = "filesystem"

    # --- Speech (FR-13) ---
    # auto | elevenlabs | openai | whisper | stub. `auto` prefers ElevenLabs Scribe
    # when a key is set, then Whisper, then the stub. `openai` is any
    # OpenAI-compatible /audio/transcriptions on OPENAI_BASE_URL with the LLM key
    # (Groq serves Whisper there: OPENAI_STT_MODEL=whisper-large-v3-turbo).
    stt_provider: str = "auto"
    openai_stt_model: str = "whisper-1"
    whisper_model: str = "base"
    # auto | cpu | cuda. `auto` tries the GPU and falls back to the CPU if CUDA is unusable.
    whisper_device: str = "auto"
    whisper_compute_type: str = "default"

    # --- ElevenLabs (practice mode voice) ---
    # Cloud vendor, kept behind the STT/TTS interfaces. Empty key = offline
    # fallbacks (Whisper/stub STT, browser speech for the personas).
    elevenlabs_api_key: str = ""
    elevenlabs_base_url: str = "https://api.elevenlabs.io"
    elevenlabs_tts_model: str = "eleven_turbo_v2_5"
    # Per-persona voice overrides as JSON, e.g. {"bhavana": "<voice_id>"}.
    persona_voices: dict[str, str] = Field(default_factory=dict)
    elevenlabs_stt_model: str = "scribe_v1"
    # auto | elevenlabs | edge | stub. `auto` uses ElevenLabs when a key is set, else the
    # browser voices; `edge` is the free Microsoft Edge neural voices (no key).
    tts_provider: str = "auto"

    # --- LLM layer (design §54) ---
    # anthropic | stub. `stub` keeps the agentic pipeline runnable offline.
    llm_provider: str = "stub"
    llm_model: str = "claude-sonnet-4-5"
    # Generic key, provider-agnostic. If unset, the adapters fall back to the
    # vendor's own conventional variable name below — someone who pastes
    # OPENAI_API_KEY into .env should not have to discover a second name.
    llm_api_key: str = ""
    openai_api_key: str = ""
    # Any OpenAI-compatible endpoint (Groq, Gemini, OpenRouter, Ollama...). Empty = OpenAI.
    openai_base_url: str = ""
    anthropic_api_key: str = ""
    # Faster model for the practice personas' short spoken lines (empty = LLM_MODEL).
    persona_llm_model: str = ""
    # The personas may live on a vendor of their own (abhinav, arena-fast): empty = the
    # main endpoint and key.
    persona_llm_base_url: str = ""
    persona_llm_api_key: str = ""
    # Reasoning effort for models that think before answering (gpt-oss on Groq).
    # Without it they spend the whole token cap thinking and return nothing, so a
    # 150-token persona line comes back empty. low | medium | high.
    llm_reasoning_effort: str = "low"
    # Models to move to while one is rate-limited, comma-separated (same endpoint and
    # key; each model has its own per-minute bucket). e.g. openai/gpt-oss-20b.
    llm_fallback_models: str = ""
    # --- The AI Interviewer platform (M14) ---
    # Sign in with the platform's session, and send results to its skill graph.
    # Off by default: the platform's launcher turns it on (PLATFORM_BRIDGE=1).
    platform_bridge: bool = False
    # The skill graph (M04), which records GD results as evidence.
    m04_url: str = "http://127.0.0.1:8104"
    llm_max_tokens: int = 2048
    llm_timeout_seconds: float = 60.0
    llm_max_retries: int = 3
    # Max LLM requests in flight at once; 0 = unlimited. Set 1-2 on small free tiers.
    llm_max_concurrency: int = 0
    # Give simulated (AI) participants spoken voices when a TTS provider can make audio.
    sim_voices: bool = True

    # --- Orchestration engine ---
    # langgraph | native. `langgraph` runs the evaluation workflow as a
    # compiled state graph with dynamic fan-out and checkpointing; `native`
    # drives the same stages with plain asyncio. Identical agents, contracts
    # and aggregator either way.
    evaluation_engine: str = "langgraph"

    # --- Evaluation dispatch ---
    # per_dimension | per_candidate. `per_dimension` sends one call per
    # specialist covering every candidate (design §49); `per_candidate` sends
    # one call per pair. Both produce identical downstream data.
    evaluation_strategy: str = "per_dimension"
    # Specialists use evidence tools and a critic audits them (vs. one-shot prompts).
    evaluation_agentic: bool = True

    # --- Tracing (services/observability) ---
    # Record every model/speech call with its timing, tokens and cost.
    trace_enabled: bool = True
    # Keep prompts and outputs in the trace. Off keeps timings and tokens only.
    trace_store_content: bool = True
    # Alerts shown on the dashboard when the last hour crosses one of these.
    alert_error_rate: float = 0.10
    alert_p95_ms: float = 20_000
    alert_reply_p95_ms: float = 6_000
    alert_cost_usd_per_hour: float = 1.0
    # Audio is kept for replay for `audio_retention_days`, then deleted by the
    # retention job. True deletes it as soon as the report is written instead.
    delete_audio_after_evaluation: bool = False
    # Deterministic score penalty per interruption a candidate made, and its cap.
    interruption_penalty_points: float = 2.0
    interruption_penalty_cap: float = 15.0

    # --- Evaluation (design §40) ---
    prompt_version: str = "1.0"
    agent_version: str = "1.0"

    # Extra browser origins allowed by CORS; empty means just FRONTEND_ORIGIN.
    # --- Process roles (one image, several services) -----------------------
    # True runs the timer, observer and evaluation worker inside the API (laptop).
    # Deployed, the API runs none and `python -m services.workers <role>` does.
    run_background_loops: bool = True
    # Fan WebSocket frames out through Redis pub/sub so several copies share a room.
    hub_fanout: bool = False

    # --- AWS ---------------------------------------------------------------
    aws_region: str = "ap-south-1"
    s3_bucket: str = ""
    sqs_queue_url: str = ""
    sqs_dead_letter_url: str = ""
    # redis | sqs
    queue_backend: str = "redis"
    polly_engine: str = "neural"

    # --- A second model vendor, used when the first one fails ---------------
    fallback_llm_model: str = ""
    fallback_llm_base_url: str = ""
    fallback_llm_api_key: str = ""

    # --- Evaluation v2 -------------------------------------------------------
    evaluation_verifier: bool = True  # drop claims whose quotes do not hold up
    evaluation_graph_model: bool = True  # model-typed contribution graph
    second_judge_model: str = ""  # a second judge; empty = one judge
    judge_disagreement_points: float = 1.5  # out of 10
    stt_accurate_model: str = ""  # second transcription pass; empty = skip
    min_quotes_per_score: int = 2

    # --- Privacy, access and limits -------------------------------------------
    consent_required: bool = False
    consent_version: str = "2026-12"
    open_role_registration: bool | None = None  # None = only when APP_ENV=local
    audio_retention_days: int = 90
    daily_session_cap: int = 0  # per student; 0 = no cap
    # The synthetic room account: not capped, and its sessions are not evaluated.
    synthetic_email: str = ""
    rate_limit_per_minute: int = 0  # per client; 0 = off

    # --- Panel worker ----------------------------------------------------------
    reconnect_hold_seconds: float = 60.0

    cors_origins: list[str] = Field(default_factory=list)

    @property
    def role_self_assignment(self) -> bool:
        """Whether sign-up may choose a role other than candidate (laptops only)."""
        if self.open_role_registration is not None:
            return self.open_role_registration
        return self.app_env == "local"

    def require_real_secrets(self) -> None:
        """Refuse to start a deployed service on the laptop's published secrets."""
        if self.app_env == "local":
            return
        unsafe = [
            name
            for name, value in (
                ("JWT_SECRET", self.jwt_secret),
                ("LIVEKIT_API_SECRET", self.livekit_api_secret),
            )
            if value.startswith(("dev-only", "devsecret"))
        ]
        if unsafe:
            raise RuntimeError(f"set real values for {', '.join(unsafe)} (APP_ENV={self.app_env})")

    @property
    def sqlalchemy_url(self) -> str:
        """Database URL: the explicit override if set, else the assembled Postgres URL."""
        # The explicit override is how tests switch to in-memory SQLite.
        if self.database_url:
            return self.database_url
        # Otherwise assemble the async Postgres URL from the individual parts.
        return (
            f"postgresql+asyncpg://{self.postgres_user}:{self.postgres_password}"
            f"@{self.postgres_host}:{self.postgres_port}/{self.postgres_db}"
        )

    @property
    def allowed_origins(self) -> list[str]:
        """Origins the API accepts cross-origin requests from."""
        # Fall back to the single frontend origin when no extras are configured.
        return self.cors_origins or [self.frontend_origin]

    @model_validator(mode="after")
    def _no_default_secrets_outside_local(self) -> "Settings":
        if self.app_env == "local":
            return self
        fields = type(self).model_fields
        weak = [n for n in self.DEFAULTED_SECRETS if getattr(self, n) == fields[n].default]
        if weak:
            raise ValueError(
                f"APP_ENV={self.app_env}: set {', '.join(n.upper() for n in weak)}; "
                "the defaults in services/common/config.py are public"
            )
        return self


@lru_cache
def get_settings() -> Settings:
    """Build the Settings object once and reuse it."""
    return Settings()


# Import this singleton wherever a setting is needed.
settings = get_settings()
