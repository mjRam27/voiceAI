"""Application settings, loaded once from the environment (.env supported)."""

from __future__ import annotations

import os
from functools import lru_cache
from typing import Literal

from dotenv import load_dotenv
from pydantic import BaseModel, Field, SecretStr


def _bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _str(name: str, default: str = "") -> str:
    raw = os.getenv(name)
    return raw.strip() if raw and raw.strip() else default


class Settings(BaseModel):
    # LiveKit (voice transport)
    livekit_url: str = ""
    livekit_api_key: str = ""
    livekit_api_secret: SecretStr = SecretStr("")

    # Models. STT and TTS use OpenAI; the LLM can be OpenAI or Anthropic.
    llm_provider: Literal["openai", "anthropic"] = "openai"
    llm_model: str = ""
    openai_api_key: SecretStr = SecretStr("")
    anthropic_api_key: SecretStr = SecretStr("")
    stt_model: str = "gpt-transcribe"
    # Languages the user may speak. gpt-transcribe accepts a list; older models use only the first.
    stt_languages: tuple[str, ...] = ("en", "de")
    tts_model: str = "gpt-4o-mini-tts"
    tts_voice: str = "alloy"

    # EspoCRM
    espocrm_url: str = "https://demo.us.espocrm.com/"
    espocrm_username: str = ""
    espocrm_password: SecretStr = SecretStr("")

    # Browser
    headless: bool = False
    slow_mo_ms: int = Field(default=120, ge=0, le=2000)
    action_timeout_ms: int = Field(default=15_000, ge=1_000)
    # Pause between "form filled" and "Save" so a spoken correction can still land.
    save_review_seconds: float = Field(default=1.5, ge=0, le=10)

    # Web UI
    web_host: str = "127.0.0.1"
    web_port: int = 8080
    public_base_url: str = ""          # e.g. https://voice.example.com  (required when deployed)
    contact_email: str = ""            # "Email me" link in the menu bar
    build_video_url: str = ""          # YouTube/Loom embed URL or an .mp4 URL for the "How it's built" page

    # Auth: Google sign-in and/or email codes sent with Resend
    session_secret: SecretStr = SecretStr("")
    google_client_id: str = ""
    google_client_secret: SecretStr = SecretStr("")
    resend_api_key: SecretStr = SecretStr("")
    resend_from: str = ""              # e.g. "Voice Agent <login@yourdomain.com>"
    allowed_emails: tuple[str, ...] = ()  # optional allowlist; empty = anyone who signs in

    # Cost and abuse limits
    max_session_seconds: int = Field(default=360, ge=30)
    idle_nudge_seconds: float = Field(default=40.0, ge=3)
    idle_end_seconds: float = Field(default=20.0, ge=5)
    max_concurrent_sessions: int = Field(default=3, ge=1)
    sessions_per_user_per_day: int = Field(default=10, ge=1)

    # Accounts, history and free minutes
    data_dir: str = "data"
    free_minutes: int = Field(default=10, ge=0)
    admin_emails: tuple[str, ...] = ()   # unlimited minutes
    auth_dev_bypass: str = "auto"        # "auto": skip sign-in locally when none is configured; "false": never

    log_level: str = "INFO"

    @property
    def google_enabled(self) -> bool:
        return bool(self.google_client_id and self.google_client_secret.get_secret_value())

    @property
    def email_login_enabled(self) -> bool:
        return bool(self.resend_api_key.get_secret_value() and self.resend_from)

    @property
    def dev_auth_bypass(self) -> bool:
        """Local development only: no sign-in configured and not deployed (AUTH_DEV_BYPASS=false disables it)."""
        if self.auth_dev_bypass.lower() in ("false", "0", "no", "off"):
            return False
        return not self.public_base_url and not self.google_enabled and not self.email_login_enabled

    @property
    def secure_cookies(self) -> bool:
        return self.public_base_url.startswith("https://")

    @property
    def resolved_llm_model(self) -> str:
        if self.llm_model:
            return self.llm_model
        return "claude-opus-5-5" if self.llm_provider == "anthropic" else "gpt-4.1-mini"

    @property
    def base_url(self) -> str:
        return self.espocrm_url.rstrip("/") + "/"

    def missing_voice_settings(self) -> list[str]:
        """Names of env vars that must be set before voice mode can run."""
        missing = []
        if not self.livekit_url:
            missing.append("LIVEKIT_URL")
        if not self.livekit_api_key:
            missing.append("LIVEKIT_API_KEY")
        if not self.livekit_api_secret.get_secret_value():
            missing.append("LIVEKIT_API_SECRET")
        if not self.openai_api_key.get_secret_value():
            missing.append("OPENAI_API_KEY")
        missing += self.missing_llm_settings()
        return sorted(set(missing))

    def missing_llm_settings(self) -> list[str]:
        if self.llm_provider == "anthropic" and not self.anthropic_api_key.get_secret_value():
            return ["ANTHROPIC_API_KEY"]
        if self.llm_provider == "openai" and not self.openai_api_key.get_secret_value():
            return ["OPENAI_API_KEY"]
        return []


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    load_dotenv(override=False)
    return Settings(
        livekit_url=_str("LIVEKIT_URL"),
        livekit_api_key=_str("LIVEKIT_API_KEY"),
        livekit_api_secret=SecretStr(_str("LIVEKIT_API_SECRET")),
        llm_provider=_str("LLM_PROVIDER", "openai").lower(),  # type: ignore[arg-type]
        llm_model=_str("LLM_MODEL"),
        openai_api_key=SecretStr(_str("OPENAI_API_KEY")),
        anthropic_api_key=SecretStr(_str("ANTHROPIC_API_KEY")),
        stt_model=_str("STT_MODEL", "gpt-transcribe"),
        stt_languages=tuple(x.strip() for x in _str("STT_LANGUAGES", "en,de").split(",") if x.strip()) or ("en",),
        tts_model=_str("TTS_MODEL", "gpt-4o-mini-tts"),
        tts_voice=_str("TTS_VOICE", "alloy"),
        espocrm_url=_str("ESPOCRM_URL", "https://demo.us.espocrm.com/"),
        espocrm_username=_str("ESPOCRM_USERNAME"),
        espocrm_password=SecretStr(_str("ESPOCRM_PASSWORD")),
        headless=_bool("HEADLESS", False),
        slow_mo_ms=int(_str("BROWSER_SLOW_MO_MS", "120")),
        action_timeout_ms=int(_str("BROWSER_TIMEOUT_MS", "15000")),
        save_review_seconds=float(_str("SAVE_REVIEW_SECONDS", "1.5")),
        web_host=_str("WEB_HOST", "127.0.0.1"),
        # Hosting platforms (Railway, Render, Fly) assign the port via PORT; it wins over WEB_PORT.
        web_port=int(_str("PORT", _str("WEB_PORT", "8080"))),
        public_base_url=_str("PUBLIC_BASE_URL").rstrip("/"),
        contact_email=_str("CONTACT_EMAIL"),
        build_video_url=_str("BUILD_VIDEO_URL"),
        session_secret=SecretStr(_str("SESSION_SECRET")),
        google_client_id=_str("GOOGLE_CLIENT_ID"),
        google_client_secret=SecretStr(_str("GOOGLE_CLIENT_SECRET")),
        resend_api_key=SecretStr(_str("RESEND_API_KEY")),
        resend_from=_str("RESEND_FROM"),
        allowed_emails=tuple(e.strip().lower() for e in _str("ALLOWED_EMAILS").split(",") if e.strip()),
        max_session_seconds=int(_str("MAX_SESSION_SECONDS", "360")),
        idle_nudge_seconds=float(_str("IDLE_NUDGE_SECONDS", "40")),
        idle_end_seconds=float(_str("IDLE_END_SECONDS", "20")),
        max_concurrent_sessions=int(_str("MAX_CONCURRENT_SESSIONS", "3")),
        sessions_per_user_per_day=int(_str("SESSIONS_PER_USER_PER_DAY", "10")),
        data_dir=_str("DATA_DIR", "data"),
        free_minutes=int(_str("FREE_MINUTES", "10")),
        admin_emails=tuple(e.strip().lower() for e in _str("ADMIN_EMAILS").split(",") if e.strip()),
        auth_dev_bypass=_str("AUTH_DEV_BYPASS", "auto"),
        log_level=_str("LOG_LEVEL", "INFO").upper(),
    )
