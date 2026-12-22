"""Application configuration (pydantic-settings, 12-factor)."""
from __future__ import annotations

import os
from functools import lru_cache
from typing import Literal
from urllib.parse import urlsplit

from pydantic import field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.core.permissions import Role


def _clean_dsn(raw: str) -> str | None:
    """Normalise a connection string pasted from a dashboard, or reject it.

    Values arrive by copy-paste, so they carry stray quotes, a trailing newline,
    or the ``psql '...'`` wrapper a console puts around the string. Each of those
    makes ``urlsplit`` see no host, and the app then treats the database as
    configured while every connection fails — a worse failure than having no DSN,
    because ``configured`` is what tells an operator the store is durable. Return
    the usable URL, or ``None`` so the next candidate name is tried.
    """
    value = raw.strip().strip("'\"").strip()
    if value.startswith("postgres://"):
        value = "postgresql://" + value[len("postgres://") :]
    if not value.startswith("postgresql://"):
        return None
    try:
        parts = urlsplit(value)
    except ValueError:
        return None
    if not parts.hostname:
        return None
    return value


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", extra="ignore", case_sensitive=False
    )

    # --- app ---
    app_name: str = "Legal AI Platform - Yemen"
    app_env: Literal["development", "staging", "production", "test"] = "development"
    log_level: str = "INFO"
    api_prefix: str = "/api/v1"

    # --- database ---
    #: Neon Postgres connection string — the platform's durable store.
    neon_database_url: str | None = None
    #: Legacy alias kept so existing deployments (and SUPABASE_DB_URL) keep working.
    supabase_db_url: str | None = None
    supabase_url: str | None = None
    supabase_anon_key: str | None = None
    supabase_service_role_key: str | None = None
    db_min_pool: int = 1
    db_max_pool: int = 10
    db_command_timeout: float = 60.0
    #: Bound on establishing a TCP/TLS connection to the database. Without it a
    #: blocked or unreachable host stalls the caller until the OS gives up
    #: (minutes), which reads as a hung command.
    db_connect_timeout: float = 10.0
    #: Apply sql/*.sql on startup, tracked in schema_migrations. On by default so
    #: a deploy can never run ahead of its schema; the files are idempotent.
    auto_migrate: bool = True

    # --- embeddings ---
    embedding_provider: Literal["hash", "openai"] = "hash"
    embedding_model: str = "text-embedding-3-large"
    embedding_dim: int = 1536
    embedding_batch_size: int = 64
    #: Timeout for one embedding request. Embedding a batch is bounded like a
    #: chat completion so a stalled provider cannot outlive the run budget.
    llm_embeddings_timeout_seconds: float = 60.0

    # --- llm ---
    llm_provider: Literal["mock", "openai", "anthropic", "openai_compatible", "gemini"] = "mock"
    llm_model: str = "gpt-4o"
    llm_api_key: str | None = None
    llm_base_url: str | None = None
    gemini_llm_model: str = "gemini-3.8-flash"
    llm_temperature: float = 0.0
    llm_max_tokens: int = 4096
    # Optional provider-specific fields for OpenAI-compatible gateways.
    llm_chat_template_kwargs: dict[str, object] = {}
    llm_timeout_seconds: float = 120.0
    #: Retries for transient provider failures (429/5xx/timeout). A rate-limited
    #: provider must not discard a drafted judgment mid-pipeline.
    llm_max_retries: int = 3
    llm_retry_base_delay_seconds: float = 2.0
    llm_retry_max_delay_seconds: float = 60.0
    #: Total wall-clock budget for one logical LLM call, retries and backoff
    #: included. Without it the budget is (llm_max_retries + 1) x
    #: llm_timeout_seconds + backoff — about 8 minutes per call, and 33 minutes
    #: for the four calls one case needs — so a provider that accepts the
    #: connection and then never answers hangs the request far past any
    #: caller's deadline and the run is killed instead of failing. Each attempt
    #: is bounded by whatever remains of this budget.
    llm_call_budget_seconds: float = 150.0
    #: When the hosted model cannot be reached at all (no internet, DNS failure,
    #: timeout), answer with the deterministic offline reasoner instead of
    #: failing the request. Set LLM_OFFLINE_FALLBACK=false to surface the error.
    llm_offline_fallback: bool = True

    # --- retrieval ---
    retrieval_top_k: int = 8
    retrieval_candidates: int = 40
    vector_weight: float = 0.65
    keyword_weight: float = 0.35
    rrf_k: int = 60
    min_citation_score: float = 0.18

    # --- legal defaults ---
    jurisdiction: str = "الجمهورية اليمنية"
    default_court_name: str = "المحكمة الابتدائية"
    default_case_type: str = "مدني"

    # --- n8n ---
    n8n_enabled: bool = False
    n8n_webhook_url: str | None = None
    n8n_hmac_secret: str | None = None

    # --- read-only GitHub repository inventory ---
    github_owner: str = "safwt771754091s-crypto"

    # --- uploads ---
    max_upload_mb: int = 25
    upload_dir: str = "./var/uploads"
    # Private Cloudflare R2 bucket dedicated to Yemeni Judiciary uploads.
    # These names intentionally do not overlap legacy AWS_* variables.
    judiciary_r2_access_key_id: str | None = None
    judiciary_r2_secret_access_key: str | None = None
    judiciary_r2_endpoint: str | None = None
    judiciary_r2_bucket: str = "yemeni-judiciary-files"
    judiciary_r2_region: str = "auto"
    judiciary_r2_presign_ttl_seconds: int = 300
    max_upload_files: int = 10
    max_case_text_chars: int = 200_000

    # --- document extraction / OCR ---
    # Scanned Yemeni court filings carry no text layer, so OCR is the only way
    # to read them. Set OCR_ENABLED=false where Tesseract is not installed.
    ocr_enabled: bool = True
    ocr_languages: str = "ara+eng"
    ocr_dpi: int = 300
    ocr_psm: int = 6
    # Gemini Vision is the serverless OCR fallback when Tesseract is unavailable.
    gemini_api_key: str | None = None
    gemini_ocr_model: str = "gemini-3.8-flash"
    gemini_ocr_timeout_seconds: float = 45.0
    # Private stateless Docker OCR worker (used on serverless hosts without Tesseract).
    ocr_service_url: str | None = None
    ocr_service_token: str | None = None
    # Bound remote OCR waits so a sleeping free worker cannot stall every PDF page.
    ocr_service_timeout_seconds: float = 25.0
    # Prefer the private local vision OCR worker over API-container Tesseract.
    ocr_remote_primary: bool = False
    # A PDF page whose embedded text layer yields fewer characters than this is
    # re-read with OCR (typical of scanned filings).
    pdf_text_min_chars: int = 80

    # --- intake / classification ---
    # Below this score the intake response flags the case type for human review.
    classification_min_confidence: float = 0.35
    intake_auto_judgment: bool = True

    # --- auth / RBAC ---
    # Signing key for access tokens. MUST be set in production; the default is
    # only usable for local development.
    jwt_secret: str = "dev-insecure-change-me-in-production"
    jwt_algorithm: str = "HS256"
    #: Keep sessions short and rotation-friendly. A 12-hour bearer token was too
    #: long-lived for a stolen judicial account.
    access_token_expire_minutes: int = 60
    backup_retention_days: int = 30
    backup_rpo_minutes: int = 60
    login_max_attempts: int = 5
    login_window_seconds: int = 600
    login_lockout_seconds: int = 900
    rate_limit_requests: int = 120
    rate_limit_window_seconds: int = 60
    rate_limit_auth_requests: int = 20
    rate_limit_auth_window_seconds: int = 60
    # The platform owner, seeded on startup if the users table is empty.
    owner_username: str = "owner"
    # No default. In production this MUST come from OWNER_PASSWORD; the seed is
    # refused when it is empty (see ``owner_seed_password``). Outside production
    # the development fallback below keeps `pytest` and a fresh checkout
    # runnable without configuration.
    owner_password: str = ""
    owner_email: str | None = None
    owner_full_name: str = "مالك المنصة"

    # When no Postgres DSN is configured the app falls back to the in-process
    # vector store, which starts empty - so legal search and judgment drafting
    # would return nothing. Loading the bundled excerpt at startup gives the
    # serverless deployment real content before the durable database is linked.
    # Disable it with SEED_SAMPLE_CORPUS=false once a database is in place.
    seed_sample_corpus: bool = True

    # Self-service signup. Enabled by default so the platform can be tried
    # without an operator; set ALLOW_SELF_SIGNUP=false to require an invitation.
    # Signups may only pick from these roles - never owner, admin or editor.
    allow_self_signup: bool = True
    signup_default_role: Role = Role.VIEWER
    signup_roles: list[Role] = [
        Role.VIEWER,
        Role.RESEARCHER,
        Role.LAWYER,
        Role.JUDGE,
        Role.PROSECUTOR,
    ]

    # --- account self-service: email, password reset, verification ---
    #: Public base URL used to build the links inside outgoing mail. Falls back
    #: to the request's own origin when unset.
    app_base_url: str | None = None

    # --- canonical host ---
    #: The one hostname the platform answers on. Every request that arrives under a
    #: different name is answered with a permanent redirect to this one, so a stale
    #: preview or a duplicate Vercel project cannot quietly serve a second, diverging
    #: copy of the app (a duplicate without NEON_DATABASE_URL would run on the
    #: in-memory store and silently lose every account).
    #:
    #: The default is the official deployment so the duplicates are retired on the
    #: next deploy without anyone having to reach the Vercel dashboard. Override it
    #: (or clear it) with CANONICAL_HOST for a self-hosted or preview deployment.
    canonical_host: str | None = "yemeni-judiciary.vercel.app"
    #: Extra hostnames that must redirect to ``canonical_host``. Listed explicitly so
    #: a Vercel preview URL - a different host every time - keeps working. Stored as
    #: a comma-separated string because pydantic-settings parses a list field as
    #: JSON, which would reject the natural ``a,b`` form; read it through
    #: :attr:`redirect_host_names`.
    redirect_hosts: str = "yemeni-judiciary-j5et.vercel.app,yemeni-judiciary-ii94.vercel.app"

    #: Allow signing in with the email address as well as the username.
    allow_email_login: bool = True
    #: Whether a new self-service account must confirm its email before the
    #: account is usable. Off by default so the platform works without a mail
    #: server; the owner can require it once SMTP/Resend is configured.
    require_email_verification: bool = False
    password_reset_expire_minutes: int = 30
    email_verify_expire_minutes: int = 1440

    # --- mail delivery ---
    #: "console" logs the message (and the link) instead of sending it, which is
    #: the default so the platform runs with no mail server. Set MAIL_PROVIDER to
    #: "smtp" or "resend" for real delivery.
    mail_provider: Literal["console", "smtp", "resend"] = "console"
    mail_from: str = "no-reply@yemen-legal.local"
    mail_from_name: str = "المنصة القانونية الذكية"
    mail_timeout_seconds: float = 10.0
    smtp_host: str | None = None
    smtp_port: int = 587
    smtp_username: str | None = None
    smtp_password: str | None = None
    smtp_use_tls: bool = True
    resend_api_key: str | None = None

    # --- Google sign-in (optional) ---
    #: When both are set, the "continue with Google" button is shown and the
    #: OAuth callback is enabled. Left empty, Google sign-in is simply absent.
    google_client_id: str | None = None
    google_client_secret: str | None = None
    google_redirect_uri: str | None = None

    @field_validator(
        "judiciary_r2_access_key_id",
        "judiciary_r2_secret_access_key",
        "judiciary_r2_endpoint",
        "llm_api_key",
        "gemini_api_key",
        "ocr_service_url",
        "ocr_service_token",
        "n8n_hmac_secret",
        "owner_email",
        "app_base_url",
        "canonical_host",
        "smtp_host",
        "smtp_username",
        "smtp_password",
        "resend_api_key",
        "google_client_id",
        "google_client_secret",
        "google_redirect_uri",
        mode="before",
    )
    @classmethod
    def _blank_to_none(cls, v: object) -> object:
        return None if isinstance(v, str) and not v.strip() else v

    @field_validator("neon_database_url", "supabase_db_url", mode="before")
    @classmethod
    def _clean_database_url(cls, v: object) -> object:
        """Reject a DSN that is present but unusable.

        pydantic-settings fills these fields straight from ``NEON_DATABASE_URL``
        and ``SUPABASE_DB_URL``, so a truncated paste would be adopted before
        ``_adopt_platform_database_url`` runs and the app would report the store
        as durable while every connection failed.
        """
        if v is None:
            return None
        if isinstance(v, str):
            return _clean_dsn(v)
        return v

    @model_validator(mode="after")
    def _adopt_platform_database_url(self) -> Settings:
        """Resolve the Postgres connection string from the environment.

        Neon is the platform's durable store, so ``NEON_DATABASE_URL`` is read
        first. A host may instead inject the same string under a generic name —
        ``DATABASE_URL`` (Vercel↔Neon integration, Heroku), ``POSTGRES_URL``,
        ``POSTGRES_PRISMA_URL`` — and ``SUPABASE_DB_URL`` remains supported as a
        legacy alias. Without any of these the app silently falls back to the
        per-instance in-memory store and every account disappears on a cold
        start.
        """
        self.gemini_api_key = (
            self.gemini_api_key
            or os.environ.get("GEMINI_API_KEY")
            or os.environ.get("GOOGLE_API_KEY")
            or None
        )
        for name in (
            "NEON_DATABASE_URL",
            "DATABASE_URL",
            "POSTGRES_URL",
            "POSTGRES_PRISMA_URL",
            "SUPABASE_DB_URL",
        ):
            value = _clean_dsn(os.environ.get(name, ""))
            if value:
                self.neon_database_url = value
                break
        return self

    @property
    def database_url(self) -> str | None:
        """The effective Postgres DSN, whatever name it arrived under."""
        return self.neon_database_url or self.supabase_db_url

    @property
    def google_enabled(self) -> bool:
        return bool(self.google_client_id and self.google_client_secret)

    @property
    def database_enabled(self) -> bool:
        return bool(self.database_url)

    @property
    def redirect_host_names(self) -> set[str]:
        """The duplicate hosts to redirect away from, lowercased for lookup."""
        return {
            part.strip().lower()
            for part in self.redirect_hosts.split(",")
            if part.strip()
        }

    @property
    def is_production(self) -> bool:
        return self.app_env == "production"

    @property
    def auth_secret(self) -> str:
        """Signing key, warning loudly when the insecure default is in use."""
        if self.jwt_secret == "dev-insecure-change-me-in-production" and self.is_production:
            raise RuntimeError(
                "JWT_SECRET must be set to a strong random value in production"
            )
        return self.jwt_secret

    # The development seed. Deliberately not a module constant that a production
    # deployment could inherit by accident: ``owner_seed_password`` only reaches
    # it after the production checks below have run.
    _DEV_OWNER_PASSWORD = "Owner@Yemen2026"

    @property
    def owner_seed_password(self) -> str:
        """The password to seed the first owner with, or raise if it is unsafe.

        In production the password must be supplied explicitly and must not be a
        credential this repository publishes — anyone who can read the source
        would otherwise become the platform owner. A missing OWNER_PASSWORD is a
        misconfiguration, not a reason to fall back to a default, so it fails
        rather than seeds.

        Outside production the published development seed is allowed so a fresh
        checkout and the test suite still run without configuration.
        """
        from app.core.security import is_known_default_password, validate_password_strength

        password = (self.owner_password or "").strip()
        if self.is_production:
            if not password:
                raise RuntimeError(
                    "OWNER_PASSWORD must be set in production: refusing to seed the "
                    "platform owner with a default or empty password"
                )
            if is_known_default_password(password):
                raise RuntimeError(
                    "OWNER_PASSWORD is a published default and is public knowledge; "
                    "set a unique password in production"
                )
            try:
                validate_password_strength(password)
            except Exception as exc:  # ValidationError, without importing it here
                raise RuntimeError(f"OWNER_PASSWORD is too weak for production: {exc}") from exc
            return password
        return password or self._DEV_OWNER_PASSWORD

    def validate_production_settings(self) -> None:
        """Fail fast on unsafe configuration when running in production.

        Checked at startup, not lazily at first use: a production deployment with
        an owner row already in the database would otherwise never reach
        ``owner_seed_password``, and would serve traffic with a credential this
        repository publishes. Both guards are evaluated so an operator sees every
        problem at once instead of one per restart.
        """
        if not self.is_production:
            return
        problems: list[str] = []
        for label, probe in (
            ("JWT_SECRET", lambda: self.auth_secret),
            ("OWNER_PASSWORD", lambda: self.owner_seed_password),
        ):
            try:
                probe()
            except RuntimeError as exc:
                problems.append(f"{label}: {exc}")
        if not self.database_enabled:
            problems.append(
                "DATABASE_URL/NEON_DATABASE_URL: production requires a durable PostgreSQL database"
            )
        if self.llm_provider == "mock":
            problems.append("LLM_PROVIDER: production requires a real hosted or compatible LLM")
        if self.embedding_provider == "hash":
            problems.append(
                "EMBEDDING_PROVIDER: production requires OpenAI-compatible embeddings"
            )
        if self.mail_provider == "console":
            problems.append(
                "MAIL_PROVIDER: production requires smtp or resend; console mail does not deliver"
            )
        if self.mail_provider == "smtp" and not self.smtp_host:
            problems.append("SMTP_HOST: required by the smtp mail provider")
        if self.mail_provider == "resend" and not self.resend_api_key:
            problems.append("RESEND_API_KEY: required by the resend mail provider")
        if self.llm_provider in {"openai", "anthropic", "openai_compatible", "gemini"}:
            if self.llm_provider == "gemini" and not (self.gemini_api_key or self.llm_api_key):
                problems.append("GEMINI_API_KEY: required by the gemini LLM provider")
            elif self.llm_provider != "gemini" and not self.llm_api_key:
                problems.append("LLM_API_KEY: required by the configured real LLM provider")
        if self.embedding_provider == "openai" and not self.llm_api_key:
            problems.append("LLM_API_KEY: required by the OpenAI embedding provider")
        if self.require_email_verification is not True:
            problems.append(
                "REQUIRE_EMAIL_VERIFICATION: production requires verified accounts"
            )
        if self.allow_self_signup:
            problems.append(
                "ALLOW_SELF_SIGNUP: disable public self-service registration in production "
                "unless it is explicitly approved"
            )
        if problems:
            raise RuntimeError(
                "unsafe production configuration — refusing to start: "
                + "; ".join(problems)
            )


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings = get_settings()
