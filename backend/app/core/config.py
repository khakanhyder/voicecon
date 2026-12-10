"""
Application configuration management using Pydantic Settings.
"""
import os
from typing import List, Optional
from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """
    Application settings with environment variable support.
    """
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=True,
        extra="allow"
    )

    # Application
    APP_NAME: str = "Voicecon"
    APP_VERSION: str = "0.1.0"
    ENVIRONMENT: str = Field(default="development", description="Environment: development, staging, production")
    DEBUG: bool = Field(default=False, description="Debug mode")
    API_V1_PREFIX: str = "/api/v1"

    # Security
    #: The placeholder every fresh checkout starts with. Named so the
    #: production guard below can recognise it rather than matching a literal
    #: in two places that could drift apart.
    DEFAULT_SECRET_KEY: str = "change-me-in-production-use-a-long-random-string"

    SECRET_KEY: str = Field(default=DEFAULT_SECRET_KEY, description="Secret key for JWT tokens")
    # Salt for deriving the credential-encryption key. MUST be stable across
    # restarts, or previously-encrypted stored credentials become undecryptable.
    ENCRYPTION_SALT: Optional[str] = None

    #: Permit outbound workflow/tool requests to private and loopback addresses.
    #:
    #: Exists for the test suite, which binds a real HTTP server on 127.0.0.1
    #: and drives a workflow webhook step at it. Off by default, and
    #: ``check_production_secrets`` refuses to start if it is ever on in
    #: production — a flag that disables an SSRF control is only safe if it
    #: cannot reach the environment the control exists to protect.
    EGRESS_ALLOW_PRIVATE: bool = False

    #: Key for encrypting stored integration credentials (OAuth tokens,
    #: per-connection API keys) in ``services/integrations/credential_manager``.
    #:
    #: This was previously undeclared, so it was read via ``os.getenv`` with a
    #: hardcoded literal fallback — which meant a deployment that never set it
    #: encrypted every tenant's third-party credentials under a key committed to
    #: this repository. Declaring it here puts it in ``.env`` resolution like
    #: every other setting, and lets ``check_production_secrets`` refuse to boot
    #: without it.
    ENCRYPTION_SECRET_KEY: Optional[str] = None
    ALGORITHM: str = "HS256"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 60 * 24 * 7  # 7 days
    REFRESH_TOKEN_EXPIRE_MINUTES: int = 60 * 24 * 30  # 30 days

    # Database
    DATABASE_URL: str = Field(default="mysql+aiomysql://root:password@localhost:3306/voicecon", description="Database URL")
    DATABASE_POOL_SIZE: int = 5
    DATABASE_MAX_OVERFLOW: int = 10

    # Redis
    REDIS_URL: str = Field(default="redis://localhost:6379/0", description="Redis URL")

    # CORS — stored as raw string; parse via cors_origins property
    BACKEND_CORS_ORIGINS: str = Field(
        default="http://localhost:3000",
        description="Allowed CORS origins (comma-separated or JSON array)"
    )

    # Public URLs Twilio's servers use to reach this backend. Twilio calls these
    # from the internet, so they must be a PUBLIC https/wss address (a deployed
    # domain or an ngrok tunnel) — never localhost.
    #   API_BASE_URL   e.g. https://your-app.onrender.com   (used to build voice/status webhook URLs)
    #   WEBSOCKET_URL  e.g. wss://your-app.onrender.com     (Twilio Media Streams socket)
    #   SERVER_HOST    host only, e.g. your-app.onrender.com (fallback if API_BASE_URL is unset)
    # If left unset, the code falls back to the inbound request's Host header.
    API_BASE_URL: Optional[str] = None
    WEBSOCKET_URL: Optional[str] = None
    SERVER_HOST: Optional[str] = None

    # API Keys - External Services
    # OpenAI
    OPENAI_API_KEY: Optional[str] = None
    OPENAI_ORG_ID: Optional[str] = None
    # Point the OpenAI client at an OpenAI-compatible gateway, e.g. OpenRouter
    # (https://openrouter.ai/api/v1). Unset means api.openai.com.
    OPENAI_BASE_URL: Optional[str] = None

    # Anthropic
    ANTHROPIC_API_KEY: Optional[str] = None

    # Deepgram (STT)
    DEEPGRAM_API_KEY: Optional[str] = None

    # ElevenLabs (TTS)
    ELEVENLABS_API_KEY: Optional[str] = None

    # Twilio (Telephony)
    TWILIO_ACCOUNT_SID: Optional[str] = None
    TWILIO_AUTH_TOKEN: Optional[str] = None
    TWILIO_PHONE_NUMBER: Optional[str] = None
    # Verify the X-Twilio-Signature on inbound webhooks. Auto-skips when no auth
    # token is configured (nothing to validate against), so local/dev without
    # Twilio creds is unaffected.
    TWILIO_VALIDATE_WEBHOOKS: bool = True
    # Public base URL Twilio calls (e.g. https://api.example.com). Used to
    # reconstruct the exact signed URL behind a TLS-terminating proxy.
    TWILIO_PUBLIC_BASE_URL: Optional[str] = None

    # Voicecon numbers (bought on the platform carrier account above)
    # Most numbers the whole platform may buy on our account in any 24 hours.
    # A ceiling on what a bug or a stolen card can cost us; 0 pauses buying.
    VOICECON_NUMBER_DAILY_PURCHASE_CAP: int = 25
    # Days a Voicecon number is held after its workspace stops paying, before
    # it is released at the carrier. 0 keeps numbers until an operator acts.
    VOICECON_NUMBER_RELEASE_GRACE_DAYS: int = 14

    # Stripe (Payments)
    STRIPE_API_KEY: Optional[str] = None  # legacy alias for STRIPE_SECRET_KEY
    STRIPE_SECRET_KEY: Optional[str] = None
    STRIPE_PUBLISHABLE_KEY: Optional[str] = None
    STRIPE_WEBHOOK_SECRET: Optional[str] = None

    # Polar (Merchant of Record) — the alternative to Stripe. Polar hosts the
    # checkout and owns the card relationship, so this app never holds a Stripe
    # key when Polar is the active provider. The access token should be an
    # organization access token with only the scopes billing needs.
    POLAR_ACCESS_TOKEN: Optional[str] = None
    POLAR_WEBHOOK_SECRET: Optional[str] = None
    #: ``sandbox`` or ``production``. Tokens are per environment.
    POLAR_SERVER: str = "sandbox"

    #: Which provider new checkouts go through: ``stripe`` or ``polar``. An
    #: existing subscription always stays with the provider it was created on.
    PAYMENT_PROVIDER: str = "stripe"

    # Free trial credit. A trial pays for its calls from the wallet, like Pay
    # As You Go, starting from this many free dollars ("credits", $1 each).
    # 0 gives no free credit. Changes apply to trials started afterwards.
    TRIAL_FREE_CREDITS: int = 5
    # A trial must save a card before its first call, so the card can be
    # charged automatically once the free credit is used up.
    TRIAL_CARD_REQUIRED: bool = True
    # Smallest automatic card charge, in whole dollars.
    AUTO_CHARGE_MINIMUM: int = 5

    @property
    def polar_configured(self) -> bool:
        return bool(self.POLAR_ACCESS_TOKEN) and "..." not in (self.POLAR_ACCESS_TOKEN or "")

    @property
    def polar_api_base(self) -> str:
        if (self.POLAR_SERVER or "").strip().lower() == "production":
            return "https://api.polar.sh"
        return "https://sandbox-api.polar.sh"

    @property
    def payment_provider(self) -> str:
        value = (self.PAYMENT_PROVIDER or "stripe").strip().lower()
        return value if value in ("stripe", "polar") else "stripe"

    @property
    def stripe_secret_key(self) -> Optional[str]:
        """Resolve the Stripe secret key (prefers STRIPE_SECRET_KEY, falls back to legacy)."""
        return self.STRIPE_SECRET_KEY or self.STRIPE_API_KEY

    # ---- Social login (Google / Apple "Sign in with") ----
    # Public URL of the frontend — used as the OAuth origin/redirect base.
    FRONTEND_URL: str = Field(default="http://localhost:3000")
    #: Public marketing site, used for affiliate referral links. Unset: the
    #: FRONTEND_URL host without its ``app.`` prefix (app.voicecon.ai -> voicecon.ai).
    LANDING_URL: Optional[str] = None

    # Google OAuth 2.0 — from Google Cloud Console → APIs & Services → Credentials
    # (OAuth 2.0 Client ID of type "Web application").
    GOOGLE_CLIENT_ID: Optional[str] = None
    GOOGLE_CLIENT_SECRET: Optional[str] = None

    # Apple "Sign in with Apple" — from the Apple Developer portal.
    #   APPLE_CLIENT_ID: the Services ID (e.g. com.voicecon.web), used as the token audience
    #   APPLE_TEAM_ID / APPLE_KEY_ID / APPLE_PRIVATE_KEY: only needed for the
    #     authorization-code exchange (refresh tokens); pure sign-in verifies the
    #     id_token and needs just APPLE_CLIENT_ID.
    APPLE_CLIENT_ID: Optional[str] = None
    APPLE_TEAM_ID: Optional[str] = None
    APPLE_KEY_ID: Optional[str] = None
    APPLE_PRIVATE_KEY: Optional[str] = None

    # Mobile app sign-in. Native SDKs issue ID tokens for the app's own ids, so
    # these are accepted as extra token audiences next to the web ones above.
    #   GOOGLE_MOBILE_CLIENT_IDS: comma-separated Android/iOS OAuth client ids
    #     (not needed when the app passes GOOGLE_CLIENT_ID as serverClientId)
    #   APPLE_BUNDLE_IDS: comma-separated iOS bundle ids (e.g. ai.voicecon.app)
    GOOGLE_MOBILE_CLIENT_IDS: Optional[str] = None
    APPLE_BUNDLE_IDS: Optional[str] = None

    # Mobile push (Firebase Cloud Messaging, HTTP v1). The service account JSON
    # from Firebase console → Project settings → Service accounts: the raw
    # JSON, the same base64-encoded, or a path to the file. Unset: push is off
    # and everything else in the mobile API still works.
    FIREBASE_SERVICE_ACCOUNT_JSON: Optional[str] = None

    @staticmethod
    def _csv(value: Optional[str]) -> list:
        return [v.strip() for v in (value or "").split(",") if v.strip()]

    @property
    def google_audiences(self) -> list:
        return [a for a in [(self.GOOGLE_CLIENT_ID or "").strip()] if a] + self._csv(self.GOOGLE_MOBILE_CLIENT_IDS)

    @property
    def apple_audiences(self) -> list:
        return [a for a in [(self.APPLE_CLIENT_ID or "").strip()] if a] + self._csv(self.APPLE_BUNDLE_IDS)

    @property
    def google_oauth_enabled(self) -> bool:
        return bool(self.GOOGLE_CLIENT_ID and self.GOOGLE_CLIENT_SECRET)

    @property
    def apple_oauth_enabled(self) -> bool:
        return bool(self.APPLE_CLIENT_ID)

    @property
    def stripe_configured(self) -> bool:
        """True when a real (non-placeholder) Stripe secret key is set.

        Restricted keys (``rk_``) count too. Accepting only ``sk_`` once left
        production with a live restricted key that passed "Test connection"
        but was treated as missing, so every checkout and every Stripe webhook
        answered "not configured".
        """
        key = (self.stripe_secret_key or "").strip()
        return key.startswith(("sk_", "rk_")) and "..." not in key

    # Mailchimp (Waitlist / marketing audience)
    #   MAILCHIMP_API_KEY        e.g. abc123def456...-us21  (the -us21 suffix is the data center)
    #   MAILCHIMP_AUDIENCE_ID    the target Audience (List) ID
    #   MAILCHIMP_SERVER_PREFIX  optional override for the data center (e.g. us21); derived
    #                            from the API key suffix when left unset.
    MAILCHIMP_API_KEY: Optional[str] = None
    MAILCHIMP_AUDIENCE_ID: Optional[str] = None
    MAILCHIMP_SERVER_PREFIX: Optional[str] = None

    @property
    def mailchimp_server_prefix(self) -> Optional[str]:
        """Data center prefix for Mailchimp API calls (e.g. 'us21').

        Prefers the explicit override, otherwise reads the '-us21' suffix that
        Mailchimp appends to every API key.
        """
        if self.MAILCHIMP_SERVER_PREFIX:
            return self.MAILCHIMP_SERVER_PREFIX
        if self.MAILCHIMP_API_KEY and "-" in self.MAILCHIMP_API_KEY:
            return self.MAILCHIMP_API_KEY.rsplit("-", 1)[-1]
        return None

    @property
    def mailchimp_configured(self) -> bool:
        """True when Mailchimp is fully configured for waitlist sign-ups."""
        return bool(
            self.MAILCHIMP_API_KEY
            and self.MAILCHIMP_AUDIENCE_ID
            and self.mailchimp_server_prefix
        )

    # SendGrid (Email)
    SENDGRID_API_KEY: Optional[str] = None
    SENDGRID_FROM_EMAIL: Optional[str] = None

    # ---- Email / SMTP ----
    # Generic SMTP transport. Fill these in to enable real email delivery; when
    # unset (and SendGrid is also unset) the app falls back to a console provider
    # that logs emails instead of sending them, so dev works with no credentials.
    #   EMAIL_PROVIDER: "auto" | "smtp" | "sendgrid" | "console"
    EMAIL_PROVIDER: str = Field(default="auto", description="Email provider selection")
    SMTP_HOST: Optional[str] = None
    SMTP_PORT: int = 587
    SMTP_USERNAME: Optional[str] = None
    SMTP_PASSWORD: Optional[str] = None
    SMTP_USE_TLS: bool = True   # STARTTLS on a plaintext port (587)
    SMTP_USE_SSL: bool = False  # implicit TLS (465); mutually exclusive with STARTTLS
    SMTP_TIMEOUT: int = 15
    # Default From identity for all outbound mail.
    EMAIL_FROM: str = Field(default="noreply@voicecon.ai", description="Default From address")
    EMAIL_FROM_NAME: str = Field(default="Voicecon", description="Default From display name")
    # Where replies go. A monitored inbox on the same domain as EMAIL_FROM: a
    # noreply From with nowhere to reply to reads as bulk mail to filters and
    # people alike. Empty disables the header.
    EMAIL_REPLY_TO: Optional[str] = Field(default="support@voicecon.ai", description="Reply-To address")
    # Name the app gives the SMTP server in EHLO. Defaults to the From domain;
    # inside a container it would otherwise be the container's random id.
    SMTP_HELO_NAME: Optional[str] = None

    # Sign-up requires confirming the email address with a one-time code. Turn
    # off only for automated tests or a closed demo — with it off, anyone can
    # register an address they do not own.
    REQUIRE_EMAIL_VERIFICATION: bool = Field(
        default=True, description="Require an emailed code before an account is created"
    )

    # Days a self-deactivated account is kept before it is permanently deleted.
    # During this window support can reactivate it from the admin console. The
    # date is fixed when the account is deactivated, so changing this affects
    # only accounts deactivated afterwards.
    ACCOUNT_DELETION_RETENTION_DAYS: int = 30

    @property
    def smtp_configured(self) -> bool:
        """SMTP is usable when at least a host is set."""
        return bool(self.SMTP_HOST)

    @property
    def sendgrid_configured(self) -> bool:
        return bool(self.SENDGRID_API_KEY)

    @property
    def resolved_email_provider(self) -> str:
        """The provider actually used given config and the EMAIL_PROVIDER hint."""
        choice = (self.EMAIL_PROVIDER or "auto").lower()
        if choice in ("smtp", "sendgrid", "console"):
            return choice
        # auto: prefer SMTP, then SendGrid, else console (log-only)
        if self.smtp_configured:
            return "smtp"
        if self.sendgrid_configured:
            return "sendgrid"
        return "console"

    @property
    def email_from_full(self) -> str:
        """RFC 5322 From header, e.g. 'Voicecon <noreply@voicecon.ai>'."""
        return f"{self.EMAIL_FROM_NAME} <{self.EMAIL_FROM}>"

    # AWS (Storage)
    AWS_ACCESS_KEY_ID: Optional[str] = None
    AWS_SECRET_ACCESS_KEY: Optional[str] = None
    AWS_S3_BUCKET: Optional[str] = None
    AWS_REGION: str = "us-east-1"
    AWS_ENDPOINT_URL: Optional[str] = None
    AWS_PUBLIC_URL: Optional[str] = None

    # Celery
    CELERY_BROKER_URL: Optional[str] = None
    CELERY_RESULT_BACKEND: Optional[str] = None

    #: Comma-separated emails promoted to platform admin at startup. The way to
    #: create the first admin on a fresh deployment; later admins can be
    #: granted from the dashboard. Only ever promotes — removing an address
    #: here does not demote anyone (do that from the dashboard).
    PLATFORM_ADMIN_EMAILS: str = ""

    # Logging
    LOG_LEVEL: str = "INFO"

    # Rate Limiting
    RATE_LIMIT_PER_MINUTE: int = 60
    #: Master switch. The middleware exists but was never installed, so the API
    #: shipped with no throttling at all; it is on by default now.
    RATE_LIMIT_ENABLED: bool = True
    #: Reads are per *user* once authenticated, and a single dashboard view
    #: fans out to a dozen endpoints, so this ceiling is about stopping
    #: scraping — not about pacing normal use.
    RATE_LIMIT_READ_PER_MINUTE: int = 300
    RATE_LIMIT_WRITE_PER_MINUTE: int = 60
    #: Unauthenticated auth traffic is keyed by IP, and one IP is a whole
    #: office, campus, mobile carrier NAT or CI runner — a 200-person company
    #: signing in at 9am is a legitimate burst. This ceiling is therefore set
    #: to stop a single host hammering the endpoint, not to stop password
    #: guessing: that is the per-account lockout in the login endpoint, which
    #: an attacker cannot dodge by changing IP.
    RATE_LIMIT_AUTH_PER_MINUTE: int = 300
    #: Failed logins allowed for one account before it is locked out briefly.
    RATE_LIMIT_LOGIN_ATTEMPTS: int = 5
    RATE_LIMIT_LOGIN_LOCKOUT_SECONDS: int = 900

    # File Upload
    MAX_UPLOAD_SIZE: int = 10 * 1024 * 1024  # 10MB

    # Sentry (Error Tracking)
    SENTRY_DSN: Optional[str] = None

    # WebSocket
    WS_MESSAGE_QUEUE_SIZE: int = 100
    WS_HEARTBEAT_INTERVAL: int = 30

    @property
    def cors_origins(self) -> List[str]:
        v = (self.BACKEND_CORS_ORIGINS or "").strip()
        if not v:
            return ["http://localhost:3000"]
        if v.startswith("["):
            import json
            try:
                return json.loads(v)
            except Exception:
                pass
        origins = [o.strip() for o in v.split(",") if o.strip()]
        return origins or ["http://localhost:3000"]

    @field_validator("CELERY_BROKER_URL", mode="before")
    @classmethod
    def assemble_celery_broker(cls, v: Optional[str], info) -> str:
        if v:
            return v
        # Default to REDIS_URL if not provided
        redis_url = info.data.get("REDIS_URL", "redis://localhost:6379/0")
        return redis_url

    @field_validator("CELERY_RESULT_BACKEND", mode="before")
    @classmethod
    def assemble_celery_backend(cls, v: Optional[str], info) -> str:
        if v:
            return v
        # Default to REDIS_URL if not provided
        redis_url = info.data.get("REDIS_URL", "redis://localhost:6379/0")
        return redis_url

    @property
    def is_production(self) -> bool:
        return self.ENVIRONMENT == "production"

    @property
    def is_development(self) -> bool:
        return self.ENVIRONMENT == "development"


#: Shortest secret we will accept in production. Not a strength measure — it
#: only catches a value someone typed by hand instead of generating.
MIN_SECRET_LENGTH = 32


class InsecureConfiguration(RuntimeError):
    """Production is configured with a secret that cannot be trusted."""


def check_production_secrets(s: "Settings") -> None:
    """Refuse to serve production traffic on placeholder or missing secrets.

    Both of these fail *silently* otherwise, which is what makes them dangerous:

    * ``SECRET_KEY`` left at its default means anyone who has read this repo can
      forge an access token for any user id. Nothing in the request path can
      detect that — a forged token verifies correctly.
    * ``ENCRYPTION_SECRET_KEY`` unset used to fall back to a literal in
      ``credential_manager``. Encryption still "worked", so no error ever
      surfaced; the stored ciphertext was simply decryptable by anyone with the
      source and a copy of the database.

    A failed boot is a loud, immediate, recoverable problem. Either of the above
    reaching production is a quiet, indefinite one. This follows the same
    reasoning as the un-caught router import in ``app.main``.
    """
    if not s.is_production:
        return

    problems: List[str] = []

    if s.SECRET_KEY == s.DEFAULT_SECRET_KEY:
        problems.append(
            "SECRET_KEY is still the placeholder from .env.example. Anyone can "
            "forge a login token for any account until it is changed."
        )
    elif len(s.SECRET_KEY) < MIN_SECRET_LENGTH:
        problems.append(
            f"SECRET_KEY is only {len(s.SECRET_KEY)} characters; it must be at "
            f"least {MIN_SECRET_LENGTH}."
        )

    if not s.ENCRYPTION_SECRET_KEY:
        problems.append(
            "ENCRYPTION_SECRET_KEY is not set. Stored integration credentials "
            "(OAuth tokens, per-connection API keys) would be encrypted with a "
            "key published in this repository."
        )
    elif len(s.ENCRYPTION_SECRET_KEY) < MIN_SECRET_LENGTH:
        problems.append(
            f"ENCRYPTION_SECRET_KEY is only {len(s.ENCRYPTION_SECRET_KEY)} "
            f"characters; it must be at least {MIN_SECRET_LENGTH}."
        )

    if not s.ENCRYPTION_SALT:
        problems.append(
            "ENCRYPTION_SALT is not set. It must be a stable per-deployment "
            "value — changing it makes existing encrypted values unreadable."
        )

    if s.EGRESS_ALLOW_PRIVATE:
        problems.append(
            "EGRESS_ALLOW_PRIVATE is enabled. That is a test-suite affordance: "
            "it lets a user-supplied workflow URL reach loopback and private "
            "addresses, including the cloud metadata endpoint. It must never be "
            "set in production."
        )

    if problems:
        raise InsecureConfiguration(
            "Refusing to start in production with insecure configuration:\n"
            + "\n".join(f"  - {p}" for p in problems)
            + "\n\nGenerate each missing value with:\n"
            "  python -c \"import secrets; print(secrets.token_urlsafe(48))\"\n"
            "and set it in the environment. ENCRYPTION_SECRET_KEY and "
            "ENCRYPTION_SALT must never change once credentials are stored "
            "without re-encrypting them first — see scripts/reencrypt_credentials.py."
        )


# Create global settings instance
settings = Settings()

# Fails the boot rather than the request. Runs at import, so it happens before
# the app binds a port and before the platform can mark the deploy healthy.
check_production_secrets(settings)


def env_value(name: str, default: Optional[str] = None) -> Optional[str]:
    """Read a configuration value from wherever it actually lives.

    ``os.getenv`` alone is wrong here and was a real, user-visible bug: pydantic
    loads ``.env`` into this Settings object but never exports it to the process
    environment. So a developer who put GOOGLE_CLIENT_ID in ``.env`` — correctly,
    and where every other setting is read from — got ``os.getenv`` returning
    None and the message "Google Sheets is not configured for OAuth on this
    server. The administrator must register an OAuth app", which sends them off
    to re-create credentials that were already there and already correct.

    Both sources are needed, in this order:

    * ``settings`` covers ``.env``. ``extra="allow"`` means keys that are not
      declared as fields (most of the per-provider OAuth credentials) still
      arrive as attributes.
    * ``os.getenv`` covers real process environment variables in deployments
      that set them directly and ship no ``.env`` file. Pydantic only reads
      os.environ for *declared* fields, so undeclared ones would be invisible
      without this fallback.
    """
    value = getattr(settings, name, None)
    if value is None or value == "":
        value = os.getenv(name, default)
    return value
