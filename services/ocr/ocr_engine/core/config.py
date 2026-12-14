"""Configuration, loaded from the environment only.

Nothing here has a usable production default for a secret. A deployment that
forgets to set the API key gets a service that refuses to start rather than one
that accepts anyone.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", extra="ignore"
    )

    app_name: str = "judicial-ocr"
    app_env: str = Field(default="development")

    # --- authentication ---
    # Comma-separated "tenant:key" pairs. The tenant is taken from the key, never
    # from the request, so a caller cannot claim another court's identity.
    api_keys: str = Field(default="")
    # Empty API_KEYS means "no key configured". Refused outright in production.
    allow_anonymous: bool = Field(default=False)

    # --- limits ---
    max_upload_mb: int = Field(default=25, ge=1, le=200)
    max_pages: int = Field(default=50, ge=1, le=500)
    max_image_pixels: int = Field(default=60_000_000, ge=1_000_000)
    request_timeout_seconds: int = Field(default=120, ge=5, le=900)
    rate_limit_per_minute: int = Field(default=30, ge=1)

    # --- OCR engine ---
    tesseract_cmd: str = Field(default="")
    tessdata_prefix: str = Field(default="")
    default_languages: str = Field(default="ara+eng")
    ocr_dpi: int = Field(default=300, ge=100, le=600)
    ocr_psm: int = Field(default=6, ge=0, le=13)
    ocr_oem: int = Field(default=1, ge=0, le=3)
    # A PDF page whose embedded text is at least this long is trusted as-is and
    # not re-read with OCR.
    pdf_text_min_chars: int = Field(default=80, ge=1)

    # --- retention ---
    # Uploads live in memory. If a caller asks for an artifact (searchable PDF,
    # hOCR) it is written here and deleted after artifact_ttl_seconds.
    artifact_dir: str = Field(default="./var/artifacts")
    artifact_ttl_seconds: int = Field(default=900, ge=60)
    # Persistent storage is opt-in and never required for OCR to work.
    enable_artifact_download: bool = Field(default=True)

    # --- CORS ---
    cors_origins: str = Field(default="")

    @field_validator("app_env")
    @classmethod
    def _known_env(cls, value: str) -> str:
        allowed = {"development", "test", "production"}
        normalised = value.strip().lower()
        if normalised not in allowed:
            raise ValueError(f"APP_ENV must be one of {sorted(allowed)}")
        return normalised

    @property
    def is_production(self) -> bool:
        return self.app_env == "production"

    def parsed_api_keys(self) -> dict[str, str]:
        """Return {api_key: tenant_id}.

        Format: ``tenant:key`` per comma-separated entry. An entry without a
        colon belongs to the tenant ``default``.
        """
        mapping: dict[str, str] = {}
        for entry in self.api_keys.split(","):
            entry = entry.strip()
            if not entry:
                continue
            if ":" in entry:
                tenant, key = entry.split(":", 1)
                tenant, key = tenant.strip(), key.strip()
            else:
                tenant, key = "default", entry
            if key:
                mapping[key] = tenant or "default"
        return mapping

    def allowed_origins(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]

    def validate_runtime(self) -> None:
        """Fail fast on a configuration that would expose the service."""
        if not self.is_production:
            return
        if self.allow_anonymous:
            raise RuntimeError(
                "Refusing to start: ALLOW_ANONYMOUS=true is not permitted when "
                "APP_ENV=production. Judicial documents require authentication."
            )
        # Checked on the parsed map, not the raw string: `tenant:` and a list of
        # empty entries both look configured and both authenticate nobody, so
        # the service would start in production with every request rejected or,
        # worse, treated as unconfigured.
        if not self.parsed_api_keys():
            raise RuntimeError(
                "Refusing to start: APP_ENV=production with no usable API_KEYS. "
                "Set API_KEYS='tenant:secret,...' with a non-empty secret."
            )

    def ensure_dirs(self) -> None:
        if self.enable_artifact_download:
            Path(self.artifact_dir).mkdir(parents=True, exist_ok=True)


@lru_cache
def get_settings() -> Settings:
    return Settings()


def reset_settings_cache() -> None:
    """Used by tests that change the environment between cases."""
    get_settings.cache_clear()
