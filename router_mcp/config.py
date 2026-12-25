"""Application settings, loaded from the environment / a local .env file.

Follows the pydantic-settings pattern used across the sibling repos (see
ort_bot/config.py). Every field carries an explicit UPPER_CASE alias so the
.env file reads like a conventional environment file.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

BASE_DIR = Path(__file__).resolve().parent.parent
ENV_PATH = BASE_DIR / ".env"
DATA_DIR = BASE_DIR / "data"

# The one family of settings that cannot be declared as fields: a provider that
# is a row in the database (ADR-0011, `openai-compat`) names its key by its own
# id, and the ids are typed in the console.
PROVIDER_KEY_RE = re.compile(r"^PROVIDER_[A-Z0-9_]+_API_KEY$")


def provider_key_env(provider_id: str) -> str:
    """`bothub` -> `PROVIDER_BOTHUB_API_KEY`, `vllm-1` -> `PROVIDER_VLLM_1_API_KEY`."""
    return "PROVIDER_" + re.sub(r"[^A-Z0-9]", "_", provider_id.upper()) + "_API_KEY"


class Settings(BaseSettings):
    # --- Server ---------------------------------------------------------
    host: str = Field(default="127.0.0.1", alias="HOST")
    port: int = Field(default=8000, alias="PORT")
    log_file: str = Field(default="logs/router.log", alias="LOG_FILE")
    log_level: str = Field(default="INFO", alias="LOG_LEVEL")
    db_path: str = Field(default=str(DATA_DIR / "router.db"), alias="DB_PATH")
    blob_dir: str = Field(default=str(DATA_DIR / "blobs"), alias="BLOB_DIR")
    # There is no shared token: `/mcp` and `/api/v1` take a project's own
    # `Authorization: Bearer mrp_…` (ADR-0011), issued in the console under
    # «Проекты». The two settings that used to let a caller in are still
    # declared, because an unknown key in `.env` stops the service from
    # starting and both are in every deployed file; nothing reads them, and
    # bootstrap says so in the log.
    retired_auth_token: str | None = Field(default=None, alias="AUTH_TOKEN")
    retired_trust_loopback: str | None = Field(
        default=None, alias="WEB_AUTH_TRUST_LOOPBACK"
    )
    # Extra Host headers /mcp accepts, comma-separated (e.g. the public domain
    # nginx forwards as `Host`). The MCP SDK guards against DNS rebinding and
    # otherwise answers 421 to anything but 127.0.0.1/localhost/[::1].
    mcp_allowed_hosts: str = Field(default="", alias="MCP_ALLOWED_HOSTS")

    # --- Web console login ------------------------------------------------
    # An htpasswd file (apr1 / bcrypt / {SHA} lines) whose users may sign in to
    # the console on /login. Unset means the console — pages and `/api/v1`
    # without a token — is open to whoever reaches the port: local development
    # only. `/mcp` asks for a project token either way.
    web_auth_htpasswd: str | None = Field(default=None, alias="WEB_AUTH_HTPASSWD")
    # Signs the session cookie. Unset: a random key is generated once and kept
    # next to the database, so sessions survive a restart.
    web_auth_secret: str | None = Field(default=None, alias="WEB_AUTH_SECRET")
    web_auth_session_days: int = Field(default=30, alias="WEB_AUTH_SESSION_DAYS")

    # --- HTTP defaults --------------------------------------------------
    http_timeout_seconds: float = Field(default=60.0, alias="HTTP_TIMEOUT_SECONDS")
    http_retries: int = Field(default=2, alias="HTTP_RETRIES")

    # --- Self identity ----------------------------------------------------
    # Who this router says it is to providers that take an app identity
    # (OpenRouter's HTTP-Referer / X-Title) when the caller supplied none:
    # requests with no app_url/app_name are made as the router itself.
    self_app_url: str = Field(default="https://mr.wildcar.org", alias="SELF_APP_URL")
    self_app_name: str = Field(default="model-router-mcp", alias="SELF_APP_NAME")

    # --- OpenRouter (chat + image catalog) ------------------------------
    openrouter_api_key: str | None = Field(default=None, alias="OPENROUTER_API_KEY")
    openrouter_base_url: str = Field(
        default="https://openrouter.ai/api/v1", alias="OPENROUTER_BASE_URL"
    )
    model_cache_ttl_seconds: int = Field(default=1800, alias="MODEL_CACHE_TTL_SECONDS")

    # --- Catalog sync ---------------------------------------------------
    # How often the background task re-reads every provider's model list.
    # 0 disables the timer; the TTL-guarded lazy sync still runs on reads.
    catalog_sync_interval_seconds: int = Field(
        default=21600, alias="CATALOG_SYNC_INTERVAL_SECONDS"
    )

    # --- DeepSeek (OpenAI-compatible chat) ------------------------------
    deepseek_api_key: str | None = Field(default=None, alias="DEEPSEEK_API_KEY")
    deepseek_base_url: str = Field(
        default="https://api.deepseek.com/v1", alias="DEEPSEEK_BASE_URL"
    )

    # --- Anthropic / Claude API -----------------------------------------
    anthropic_api_key: str | None = Field(default=None, alias="ANTHROPIC_API_KEY")
    anthropic_base_url: str = Field(
        default="https://api.anthropic.com", alias="ANTHROPIC_BASE_URL"
    )
    claude_api_model: str = Field(
        default="claude-sonnet-4-6", alias="CLAUDE_API_MODEL"
    )

    # --- Deepgram (speech-to-text) --------------------------------------
    deepgram_api_key: str | None = Field(default=None, alias="DEEPGRAM_API_KEY")
    deepgram_base_url: str = Field(
        default="https://api.deepgram.com/v1", alias="DEEPGRAM_BASE_URL"
    )
    deepgram_model: str = Field(default="nova-2", alias="DEEPGRAM_MODEL")

    # --- ElevenLabs (text-to-speech) ------------------------------------
    elevenlabs_api_key: str | None = Field(default=None, alias="ELEVENLABS_API_KEY")
    elevenlabs_base_url: str = Field(
        default="https://api.elevenlabs.io", alias="ELEVENLABS_BASE_URL"
    )
    elevenlabs_tts_model: str = Field(
        default="eleven_multilingual_v2", alias="ELEVENLABS_TTS_MODEL"
    )
    elevenlabs_tts_voice_name: str = Field(default="Nadia", alias="ELEVENLABS_TTS_VOICE_NAME")
    elevenlabs_tts_voice_id: str | None = Field(default=None, alias="ELEVENLABS_TTS_VOICE_ID")

    # --- Yandex SpeechKit (text-to-speech) --------------------------------
    yandex_api_key: str | None = Field(default=None, alias="YANDEX_API_KEY")
    yandex_tts_base_url: str = Field(
        default="https://tts.api.cloud.yandex.net", alias="YANDEX_TTS_BASE_URL"
    )
    yandex_tts_voice: str = Field(default="marina", alias="YANDEX_TTS_VOICE")
    # Needed only with IAM-token auth; an Api-Key already carries the folder.
    yandex_folder_id: str | None = Field(default=None, alias="YANDEX_FOLDER_ID")

    # --- Replicate (predictions; mostly billed per second of compute) ----
    replicate_api_token: str | None = Field(default=None, alias="REPLICATE_API_TOKEN")
    replicate_base_url: str = Field(
        default="https://api.replicate.com/v1", alias="REPLICATE_BASE_URL"
    )
    # Which models the registry carries, comma separated `owner/name` or
    # `owner/name:task`. Replicate publishes thousands; a registry is a curated
    # list, not a mirror. Empty means the adapter reports no catalog at all —
    # never an empty one, which the sync would read as "deprecate everything".
    replicate_models: str = Field(default="", alias="REPLICATE_MODELS")
    # Hold the create call open this long for a synchronous answer; the API caps
    # it at 60. A fast image then never enters the poll loop at all.
    replicate_wait_seconds: int = Field(default=60, alias="REPLICATE_WAIT_SECONDS")
    # Give up and cancel after this. Also sent as `Cancel-After`, so a prediction
    # this process abandons stops billing instead of running to completion.
    replicate_poll_deadline_seconds: int = Field(
        default=900, alias="REPLICATE_POLL_DEADLINE_SECONDS"
    )
    replicate_poll_min_interval_seconds: float = Field(
        default=1.0, alias="REPLICATE_POLL_MIN_INTERVAL_SECONDS"
    )
    replicate_poll_max_interval_seconds: float = Field(
        default=10.0, alias="REPLICATE_POLL_MAX_INTERVAL_SECONDS"
    )
    # How long a model's version hash and input schema are cached in process.
    replicate_model_ttl_seconds: int = Field(default=3600, alias="REPLICATE_MODEL_TTL_SECONDS")
    # Results are fetched into the blob store because Replicate's own links
    # expire in about an hour. Bigger ones stay links and say so.
    replicate_max_output_mb: float = Field(default=32.0, alias="REPLICATE_MAX_OUTPUT_MB")
    replicate_max_output_files: int = Field(default=8, alias="REPLICATE_MAX_OUTPUT_FILES")
    # Put the model's own progress output on the run timeline.
    replicate_stream_logs: bool = Field(default=True, alias="REPLICATE_STREAM_LOGS")

    # --- Handing our own files to a provider ------------------------------
    # A provider that takes file inputs by URL needs to reach ours. Empty means
    # no such host exists and only small files (inline data URIs) can be sent.
    # Set it to a domain that resolves to this service, e.g. https://blob.example.org
    public_blob_base_url: str | None = Field(default=None, alias="PUBLIC_BLOB_BASE_URL")
    # Links are signed and expire: blobs hold user requests and answers, and
    # "every blob is public" is a different and much worse thing than "this file,
    # for the next few minutes".
    public_blob_url_ttl_seconds: int = Field(
        default=900, alias="PUBLIC_BLOB_URL_TTL_SECONDS"
    )
    # The HMAC key. Without it no public link is ever issued, which is the safe
    # default: an unsigned public path would serve any ref to anyone who guesses.
    public_blob_signing_key: str | None = Field(default=None, alias="PUBLIC_BLOB_SIGNING_KEY")

    # --- Local models (computed in this process) -------------------------
    # Where `deploy/fetch-models.sh` puts the weights; one subdirectory per model
    # (`uvdoc/UVDoc_grid.onnx` + `.data`). Missing files answer
    # `model_not_loaded`, an installation error rather than a request one.
    local_models_dir: str = Field(default=str(DATA_DIR / "models"), alias="LOCAL_MODELS_DIR")
    # How many local runs may compute at once. Two because inference shares the
    # CPU with the router itself: a third concurrent run would slow every `chat`
    # answer in the same process, so it waits for a slot instead.
    local_max_concurrency: int = Field(default=2, alias="LOCAL_MAX_CONCURRENCY")
    # A local run past this answers `timeout` (retriable); the thread finishes
    # on its own and keeps its slot until it does.
    local_run_timeout_seconds: float = Field(default=60.0, alias="LOCAL_RUN_TIMEOUT_SECONDS")

    # --- Codex (OAuth image generation) ---------------------------------
    codex_auth_path: str | None = Field(default=None, alias="CODEX_AUTH_PATH")
    codex_base_url: str = Field(
        default="https://chatgpt.com/backend-api/codex", alias="CODEX_BASE_URL"
    )
    # HTTP proxy for codex-oauth alone (its requests and its token refresh);
    # every other provider keeps the process's own way out. Empty = no override.
    codex_proxy_url: str | None = Field(default=None, alias="CODEX_PROXY_URL")
    # The text model that *calls* the image tool; the picture itself comes from
    # `codex_image_tool_model`. Empty, the default: the first model of the
    # account's own catalog that is active in the registry (ADR-0014). A slug
    # here leads while its codex-oauth row is active (ADR-0010). No slug belongs
    # in the code: three died under a running service in 2026.
    codex_image_main_model: str = Field(default="", alias="CODEX_IMAGE_MAIN_MODEL")
    # The model named in the `image_generation` tool — and the id of the registry
    # row an image request is logged under. The backend does not read it (nor
    # the tool's size and quality): every slug, real or made up, draws with its
    # own `gpt-image-2-codex` at `auto`/`auto` (checked 2026-09-10). What it did
    # apply is logged in `usage_raw` as `backend_image_model`, `actual_size`,
    # `actual_quality`. Changing this value renames the row, nothing more.
    codex_image_tool_model: str = Field(default="gpt-image-2", alias="CODEX_IMAGE_TOOL_MODEL")
    # The model list requires a client version and hides every model whose
    # `minimal_client_version` is above it. The router is not the CLI and speaks
    # plain `/responses`, so the default is above any release: a real number goes
    # stale (on 2026-12-22 "0.146.0" listed one model of nine).
    codex_client_version: str = Field(default="999.0.0", alias="CODEX_CLIENT_VERSION")
    codex_image_size: str = Field(default="1024x1536", alias="CODEX_IMAGE_SIZE")
    codex_image_quality: str = Field(default="medium", alias="CODEX_IMAGE_QUALITY")

    # --- CLI engines ----------------------------------------------------
    # No `--model`: the CLI then takes its own default.
    codex_command: str = Field(default="codex exec", alias="CODEX_COMMAND")
    claude_command: str = Field(default="claude", alias="CLAUDE_COMMAND")
    cli_run_timeout_sec: int = Field(default=1800, alias="CLI_RUN_TIMEOUT_SEC")
    # The claude CLI reports `total_cost_usd` whether it ran against an API key
    # or a subscription. Under a subscription that sum was never charged, so it
    # is logged as notional and kept out of real-money totals.
    claude_cli_subscription: bool = Field(default=True, alias="CLAUDE_CLI_SUBSCRIPTION")
    # The same question about codex: signed in with a ChatGPT account (true) or
    # with an API key. Only a subscription answers past a project's spent limit.
    codex_cli_subscription: bool = Field(default=True, alias="CODEX_CLI_SUBSCRIPTION")
    # Comma-separated list of directory prefixes a CLI request may use as cwd.
    cli_allowed_cwd_roots: str = Field(default="", alias="CLI_ALLOWED_CWD_ROOTS")
    # Default working directory for CLI runs; empty = the router process cwd.
    cli_default_cwd: str | None = Field(default=None, alias="CLI_DEFAULT_CWD")

    # --- Runs in flight --------------------------------------------------
    # How many runs the console may have going at once. Three because the whole
    # service shares one SQLite connection behind one write lock, and a
    # multi-model run of six would queue on that lock at exactly the moment the
    # operator is watching six timelines tick (concept §21, open question 5).
    max_concurrent_runs: int = Field(default=3, alias="MAX_CONCURRENT_RUNS")
    # How long a finished run stays in the in-process registry, for the tab that
    # was closed and reopened. The log is the durable record; this is a cache.
    run_registry_size: int = Field(default=200, alias="RUN_REGISTRY_SIZE")

    # --- Invitations ------------------------------------------------------
    # How soon an application is usually decided, in the administrator's own
    # words («в течение дня»). Shown to the applicant; empty says nothing.
    invite_decision_usually: str = Field(default="", alias="INVITE_DECISION_USUALLY")

    # --- Retention --------------------------------------------------------
    # 0 means "keep forever", which is what the service did before there was a
    # policy at all — so an installation that never sets these behaves as it did.
    log_retention_days: int = Field(default=0, alias="LOG_RETENTION_DAYS")
    # Response files are the bulk on disk; they can go earlier than the rows
    # that point at them, which then show the payload as no longer stored.
    blob_retention_days: int = Field(default=0, alias="BLOB_RETENTION_DAYS")
    # Runs the purge on a timer. 0 leaves it to the button on «Обзор».
    retention_sweep_interval_seconds: int = Field(
        default=86400, alias="RETENTION_SWEEP_INTERVAL_SECONDS"
    )

    # --- Notifications (a failed run reaches the operator) ---------------
    # Telegram first: a bot token from @BotFather and the chat(s) to write to,
    # comma separated (a personal chat id, or a group's negative id). Both empty
    # means the channel is off and nothing is ever sent.
    notify_telegram_bot_token: str | None = Field(default=None, alias="NOTIFY_TELEGRAM_BOT_TOKEN")
    notify_telegram_chat_ids: str = Field(default="", alias="NOTIFY_TELEGRAM_CHAT_IDS")
    notify_telegram_api_base: str = Field(
        default="https://api.telegram.org", alias="NOTIFY_TELEGRAM_API_BASE"
    )
    # E-mail, the second channel: plain SMTP. On only when both a recipient and
    # a host are set; STARTTLS on the usual submission port by default.
    notify_email_to: str = Field(default="", alias="NOTIFY_EMAIL_TO")
    notify_email_from: str | None = Field(default=None, alias="NOTIFY_EMAIL_FROM")
    notify_smtp_host: str | None = Field(default=None, alias="NOTIFY_SMTP_HOST")
    notify_smtp_port: int = Field(default=587, alias="NOTIFY_SMTP_PORT")
    notify_smtp_user: str | None = Field(default=None, alias="NOTIFY_SMTP_USER")
    notify_smtp_password: str | None = Field(default=None, alias="NOTIFY_SMTP_PASSWORD")
    notify_smtp_starttls: bool = Field(default=True, alias="NOTIFY_SMTP_STARTTLS")
    # Error codes (domain/errors.py `code`) that never page anyone: failures
    # that are a property of the request, not of the service. A refused
    # picture repeats for every retry of that picture and teaches the operator
    # nothing; an empty account (`insufficient_credits`) is exactly what the
    # channel exists for and is deliberately not in this list.
    notify_mute_codes: str = Field(
        default="content_filter,response_truncated,empty_response,bad_request,image_too_large",
        alias="NOTIFY_MUTE_CODES",
    )
    # Applications (`request_logs.app`) or callers (`external_user_id`) whose
    # failures stay in the log only, comma separated — a test bench, a client
    # known to send garbage. Empty means everyone's failures count.
    notify_mute_apps: str = Field(default="", alias="NOTIFY_MUTE_APPS")
    notify_mute_users: str = Field(default="", alias="NOTIFY_MUTE_USERS")
    # The same failure (code + provider + model) is sent once per window; the
    # repeats are counted and the count travels with the next message. 73 image
    # refusals in a day must not be 73 messages.
    notify_cooldown_seconds: int = Field(default=600, alias="NOTIFY_COOLDOWN_SECONDS")

    # --- Routing defaults (per modality) --------------------------------
    default_chat_model: str | None = Field(default=None, alias="DEFAULT_CHAT_MODEL")
    default_image_model: str | None = Field(default=None, alias="DEFAULT_IMAGE_MODEL")
    default_stt_model: str | None = Field(default=None, alias="DEFAULT_STT_MODEL")
    default_tts_model: str | None = Field(default=None, alias="DEFAULT_TTS_MODEL")

    # --- the dollar in roubles (ADR-0011, wave D) --------------------------
    # Where the daily rate comes from: `cbr` reads the Central Bank's public
    # feed, `off` never calls out and leaves the rate to the operator, who
    # types it in the console. A limit is counted in roubles, so an
    # installation with dollar providers and limits needs one or the other.
    fx_source: str = Field(default="cbr", alias="FX_SOURCE")
    fx_cbr_url: str = Field(
        default="https://www.cbr.ru/scripts/XML_daily.asp", alias="FX_CBR_URL"
    )
    # The feed changes once a working day, in the afternoon; four reads a day
    # catch it without anybody having to know the hour.
    fx_refresh_interval_seconds: int = Field(
        default=21600, alias="FX_REFRESH_INTERVAL_SECONDS"
    )

    # --- update from the console (SPEC 53) ---------------------------------
    # Who starts the update runner: `auto` lets this process start it when it
    # may write its own checkout (and says why not otherwise), `request`
    # leaves it to the host's path unit (deploy/model-router-mcp-update.*),
    # `direct` is `auto` on the operator's word that a supervisor restarts the
    # service, `off` hides the buttons. The target is always the head of this branch on
    # `origin`; the extras are what the package is reinstalled with when
    # `pyproject.toml` changes.
    self_update: str = Field(default="auto", alias="SELF_UPDATE")
    self_update_branch: str = Field(default="main", alias="SELF_UPDATE_BRANCH")
    self_update_extras: str = Field(default="anthropic,local", alias="SELF_UPDATE_EXTRAS")

    # `extra="allow"` only so that `PROVIDER_<ID>_API_KEY` lines survive the
    # load; the validator below refuses every other unknown key, exactly as the
    # default `forbid` did. A typo in `.env` still stops the start.
    model_config = SettingsConfigDict(
        env_file=str(ENV_PATH), env_file_encoding="utf-8", case_sensitive=False,
        extra="allow",
    )

    @model_validator(mode="after")
    def _fx_source_is_known(self) -> "Settings":
        # A typo here must not fall back to calling out: `FX_SOURCE=none` on a
        # host that may not reach the bank would otherwise poll it all the same.
        value = (self.fx_source or "").strip().lower()
        if value not in ("cbr", "off"):
            raise ValueError(f"FX_SOURCE must be cbr or off, got {self.fx_source!r}")
        self.fx_source = value
        return self

    @model_validator(mode="after")
    def _self_update_is_known(self) -> "Settings":
        # Same rule as FX_SOURCE: a typo must not quietly mean "on".
        value = (self.self_update or "").strip().lower()
        if value not in ("auto", "direct", "request", "off"):
            raise ValueError(
                f"SELF_UPDATE must be auto, direct, request or off, got {self.self_update!r}"
            )
        self.self_update = value
        # These two end up on git's and pip's command lines. Refused here, at
        # the start, and not in the runner, where nobody would see why.
        if not re.fullmatch(r"[A-Za-z0-9._/][A-Za-z0-9._/-]{0,99}", self.self_update_branch or ""):
            raise ValueError(f"SELF_UPDATE_BRANCH is not a branch name: {self.self_update_branch!r}")
        if not re.fullmatch(r"[A-Za-z0-9_,-]*", self.self_update_extras or ""):
            raise ValueError(f"SELF_UPDATE_EXTRAS is not a list of extras: {self.self_update_extras!r}")
        return self

    @model_validator(mode="after")
    def _only_provider_keys_are_extra(self) -> "Settings":
        unknown = sorted(
            key for key in (self.model_extra or {})
            if not PROVIDER_KEY_RE.match(str(key).upper())
        )
        if unknown:
            raise ValueError(
                "Unknown setting(s): " + ", ".join(k.upper() for k in unknown)
                + ". The only undeclared keys accepted are PROVIDER_<ID>_API_KEY."
            )
        return self

    def provider_api_key(self, provider_id: str) -> str | None:
        """The key of a provider row, by the row's id; None when there is none.

        Read from the process environment first (systemd `EnvironmentFile`, a
        launchd plist), then from the `.env` this object was loaded from. Read
        once per process like every other secret here: a key added later needs
        a restart, a server that takes no key needs nothing.
        """
        name = provider_key_env(provider_id)
        value = os.environ.get(name)
        if not value:
            extra = self.model_extra or {}
            value = extra.get(name.lower()) or extra.get(name)
        value = (value or "").strip()
        return value or None

    def allowed_cwd_roots(self) -> list[str]:
        return [p.strip() for p in self.cli_allowed_cwd_roots.split(",") if p.strip()]

    @staticmethod
    def _csv(value: str | None) -> list[str]:
        return [p.strip() for p in (value or "").split(",") if p.strip()]

    def mcp_allowed_host_list(self) -> list[str]:
        return self._csv(self.mcp_allowed_hosts)

    def notify_chat_ids(self) -> list[str]:
        return self._csv(self.notify_telegram_chat_ids)

    def notify_recipients(self) -> list[str]:
        return self._csv(self.notify_email_to)

    def notify_muted_codes(self) -> set[str]:
        return set(self._csv(self.notify_mute_codes))

    def notify_muted_apps(self) -> set[str]:
        return set(self._csv(self.notify_mute_apps))

    def notify_muted_users(self) -> set[str]:
        return set(self._csv(self.notify_mute_users))


def load_settings() -> Settings:
    return Settings()
