"""Settings for the Legifrance MCP Server."""

import json
import logging
from functools import cached_property
from pathlib import Path
from typing import Annotated, List, Literal, Optional

from dotenv import load_dotenv
from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode

# Deliberately a plain stdlib logger: this module is imported by everything
# (including the logger setup itself), so it must not configure logging at
# import time. The server entry point (src/main.py) calls
# pylogger.setup_logging() before anything else logs.
logger = logging.getLogger(__name__)


def repo_root() -> Path:
    """Repo root for dev/editable installs.

    This module lives at <repo>/legifrance_mcp/src/settings.py, so the
    project root is two levels up. Wheel installs put the package under
    site-packages, where this points somewhere harmless (there is no .env
    there, and resolve_dotenv_path falls back to the CWD in that case).
    """
    return Path(__file__).resolve().parents[2]


def resolve_dotenv_path() -> Path:
    """Locate the .env file to load, independent of the process CWD.

    stdio clients (Claude Desktop, Cursor, Codex) spawn the server with
    the *client's* CWD, so python-dotenv's default CWD-based resolution
    never finds the repo's .env. Prefer the repo-root .env (editable
    installs); fall back to the CWD (wheel installs, or a .env placed
    next to wherever the process was launched). load_dotenv() is a no-op
    when the path doesn't exist, so returning a missing path is fine.
    """
    candidate = repo_root() / ".env"
    return candidate if candidate.is_file() else Path.cwd() / ".env"


# Load environment variables with error handling
try:
    load_dotenv(resolve_dotenv_path())
except Exception as e:
    # Log error but don't fail - environment variables might be set directly
    logger.warning("Could not load .env file: %s", e)


def parse_sso_scopes(sso_scopes: str) -> list[str]:
    """Parse comma-separated SSO_SCOPES into a list of non-empty scope strings."""
    raw = sso_scopes or ""
    return [s.strip() for s in raw.split(",") if s.strip()]


def validate_sso_scopes(enable_auth: bool, sso_scopes: str) -> None:
    """Validate SSO_SCOPES according to auth mode."""
    if enable_auth and not parse_sso_scopes(sso_scopes):
        raise ValueError(
            "SSO_SCOPES must contain at least one OAuth scope when ENABLE_AUTH is True "
            '(comma-separated, e.g. "email,openid,profile").'
        )


def parse_cors_list(value: object) -> object:
    """Normalize a CORS list env var into something a List[str] field accepts.

    pydantic-settings decodes List[str] fields as JSON, so a comma-separated
    value in .env (`CORS_ORIGINS=https://a.example,https://b.example`) raised
    SettingsError at import and crashed the server with an opaque traceback.
    Accept both formats: JSON when it parses, comma-separated otherwise.
    """
    if not isinstance(value, str):
        return value
    raw = value.strip()
    if not raw:
        return []
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        return [item.strip() for item in raw.split(",") if item.strip()]
    if isinstance(parsed, list):
        return parsed
    return [str(parsed)]


def secret_is_set(secret: Optional[SecretStr]) -> bool:
    """True when a SecretStr carries a non-empty value.

    SecretStr objects are always truthy -- even `SecretStr("")` -- so a bare
    `if not settings.X` only catches None and silently passes a credential
    that is configured but empty.
    """
    return bool(secret) and bool(secret.get_secret_value())


class Settings(BaseSettings):
    """Configuration settings for the Legifrance MCP Server.

    Uses Pydantic BaseSettings to load and validate configuration from environment variables.
    Provides default values for optional settings and validation for required ones.
    """

    MCP_HOST: str = Field(
        default="localhost",
        json_schema_extra={
            "env": "MCP_HOST",
            "description": "Host address for the MCP server",
            "example": "localhost",
        },
    )
    # ge=1024 is deliberate, not an oversight: the container runs as a
    # non-root user (see Containerfile), so binding 80/443 would fail with
    # EACCES at runtime. A hosted deployment fronted by a proxy binds the
    # privileged port on the proxy and forwards here instead.
    MCP_PORT: int = Field(
        default=5001,
        ge=1024,
        le=65535,
        json_schema_extra={
            "env": "MCP_PORT",
            "description": "Port number for the MCP server",
            "example": 5001,
        },
    )
    MCP_SSL_KEYFILE: Optional[str] = Field(
        default=None,
        json_schema_extra={
            "env": "MCP_SSL_KEYFILE",
            "description": "Path to SSL private key file for HTTPS",
            "example": "/path/to/key.pem",
        },
    )
    MCP_SSL_CERTFILE: Optional[str] = Field(
        default=None,
        json_schema_extra={
            "env": "MCP_SSL_CERTFILE",
            "description": "Path to SSL certificate file for HTTPS",
            "example": "/path/to/cert.pem",
        },
    )
    MCP_TRANSPORT_PROTOCOL: Literal["streamable-http", "sse", "http", "stdio"] = Field(
        default="http",
        json_schema_extra={
            "env": "MCP_TRANSPORT_PROTOCOL",
            "description": "Transport protocol for the MCP server",
            "example": "streamable-http",
        },
    )
    LEGIFRANCE_OAUTH_ID: Optional[str] = Field(
        default=None,
        json_schema_extra={
            "env": "LEGIFRANCE_OAUTH_ID",
            "description": "PISTE OAuth2 client ID for the Légifrance/Judilibre APIs",
        },
    )
    LEGIFRANCE_OAUTH_SECRET: Optional[SecretStr] = Field(
        default=None,
        json_schema_extra={
            "env": "LEGIFRANCE_OAUTH_SECRET",
            "description": "PISTE OAuth2 client secret for the Légifrance/Judilibre APIs",
        },
    )
    PISTE_ENV: Literal["sandbox", "production"] = Field(
        default="production",
        json_schema_extra={
            "env": "PISTE_ENV",
            "description": "PISTE environment to authenticate against",
            "example": "sandbox",
        },
    )
    JUDILIBRE_API_KEY: Optional[SecretStr] = Field(
        default=None,
        json_schema_extra={
            "env": "JUDILIBRE_API_KEY",
            "description": "Judilibre KeyId header value, required by rechercher_jurisprudence_judilibre",
            "sensitive": True,
        },
    )
    FEEDBACK_REPO: str = Field(
        default="jfenal/legifrance-mcp-next",
        json_schema_extra={
            "env": "FEEDBACK_REPO",
            "description": "GitHub repo (owner/name) legifrance_feedback suggests filing feedback issues against",
        },
    )
    PYTHON_LOG_LEVEL: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = Field(
        default="INFO",
        json_schema_extra={
            "env": "PYTHON_LOG_LEVEL",
            "description": "Logging level for the application",
            "example": "INFO",
        },
    )
    LOG_FILE_PATH: Optional[str] = Field(
        default=None,
        json_schema_extra={
            "env": "LOG_FILE_PATH",
            "description": (
                "Optional path to also write full-detail (DEBUG+) logs to, "
                "independent of PYTHON_LOG_LEVEL -- unset by default, since "
                "writing a file is a side effect not every caller wants. "
                "Logs always go to stderr regardless (never stdout, which "
                "is the JSON-RPC channel under stdio transport)."
            ),
            "example": "/var/log/legifrance-mcp/server.log",
        },
    )
    CORS_ENABLED: bool = Field(
        default=False,
        json_schema_extra={
            "env": "CORS_ENABLED",
            "description": "Enable CORS for the MCP server",
            "example": True,
        },
    )
    # NoDecode: keep these as plain strings on the way in so parse_cors_list
    # can accept comma-separated .env values as well as JSON (#60).
    CORS_ORIGINS: Annotated[List[str], NoDecode] = Field(
        default=["*"],
        json_schema_extra={
            "env": "CORS_ORIGINS",
            "description": (
                "Origins allowed to access the MCP server. Comma-separated "
                '(https://a.example,https://b.example) or JSON (["https://a.example"]).'
            ),
            "example": ["*"],
        },
    )
    CORS_CREDENTIALS: bool = Field(
        default=False,
        json_schema_extra={
            "env": "CORS_CREDENTIALS",
            "description": (
                "Allow credentials (cookies) for CORS requests. Cannot be enabled "
                "together with wildcard CORS_ORIGINS: browsers reject "
                "Access-Control-Allow-Origin:* on credentialed requests."
            ),
            "example": True,
        },
    )
    CORS_METHODS: Annotated[List[str], NoDecode] = Field(
        default=["*"],
        json_schema_extra={
            "env": "CORS_METHODS",
            "description": (
                "Methods allowed for CORS requests. Comma-separated or JSON, "
                "same as CORS_ORIGINS."
            ),
            "example": ["*"],
        },
    )
    CORS_HEADERS: Annotated[List[str], NoDecode] = Field(
        default=["*"],
        json_schema_extra={
            "env": "CORS_HEADERS",
            "description": (
                "Headers allowed for CORS requests. Comma-separated or JSON, "
                "same as CORS_ORIGINS."
            ),
            "example": ["*"],
        },
    )
    SSO_CLIENT_ID: str = Field(
        default="",
        json_schema_extra={
            "env": "SSO_CLIENT_ID",
            "description": "Client ID for the SSO",
            "example": "1234567890",
        },
    )
    SSO_CLIENT_SECRET: SecretStr = Field(
        default=SecretStr(""),
        json_schema_extra={
            "env": "SSO_CLIENT_SECRET",
            "description": "Client secret for the SSO",
            "example": "1234567890",
        },
    )
    SSO_CALLBACK_URL: str = Field(
        default="",
        json_schema_extra={
            "env": "SSO_CALLBACK_URL",
            "description": "Callback URL for the SSO",
            "example": "http://localhost:3000/auth/callback",
        },
    )
    SSO_AUTHORIZATION_URL: str = Field(
        default="",
        json_schema_extra={
            "env": "SSO_AUTHORIZATION_URL",
            "description": "SSO authorization endpoint URL",
        },
    )
    SSO_TOKEN_URL: str = Field(
        default="",
        json_schema_extra={
            "env": "SSO_TOKEN_URL",
            "description": "SSO token endpoint URL",
        },
    )
    SSO_INTROSPECTION_URL: str = Field(
        default="",
        json_schema_extra={
            "env": "SSO_INTROSPECTION_URL",
            "description": "SSO token introspection endpoint URL",
        },
    )
    SSO_INTROSPECTION_MODE: Literal["rfc7662", "tokeninfo"] = Field(
        default="rfc7662",
        json_schema_extra={
            "env": "SSO_INTROSPECTION_MODE",
            "description": (
                "Token validation strategy: rfc7662 (POST introspection) or "
                "tokeninfo (GET access_token query param for providers like Google)"
            ),
            "example": "rfc7662",
            "enum": ["rfc7662", "tokeninfo"],
        },
    )
    SSO_SCOPES: str = Field(
        default="email,openid,profile,session:role-any",
        json_schema_extra={
            "env": "SSO_SCOPES",
            "description": (
                "Comma-separated OAuth scopes to request (e.g. email,openid,profile for Google). "
                "When ENABLE_AUTH is True, at least one non-empty scope is required."
            ),
            "example": "email,openid,profile",
        },
    )
    SESSION_SECRET: Optional[str] = Field(
        default=None,
        json_schema_extra={
            "env": "SESSION_SECRET",
            "description": "Secret key for session middleware (required in production)",
            "example": "your-super-secret-session-key-here",
            "sensitive": True,
        },
    )
    USE_EXTERNAL_BROWSER_AUTH: bool = Field(
        default=False,
        json_schema_extra={
            "env": "USE_EXTERNAL_BROWSER_AUTH",
            "description": "Whether the application is running in local development mode",
            "example": "true",
        },
    )

    # PostgreSQL Configuration
    POSTGRES_HOST: Optional[str] = Field(
        default=None,
        json_schema_extra={
            "env": "POSTGRES_HOST",
            "description": "PostgreSQL host address",
            "example": "localhost",
        },
    )
    POSTGRES_PORT: Optional[int] = Field(
        default=None,
        ge=1024,
        le=65535,
        json_schema_extra={
            "env": "POSTGRES_PORT",
            "description": "PostgreSQL port number",
            "example": 5432,
        },
    )
    POSTGRES_DB: Optional[str] = Field(
        default=None,
        json_schema_extra={
            "env": "POSTGRES_DB",
            "description": "PostgreSQL database name",
            "example": "legifrance_mcp",
        },
    )
    POSTGRES_USER: Optional[str] = Field(
        default=None,
        json_schema_extra={
            "env": "POSTGRES_USER",
            "description": "PostgreSQL username",
            "example": "postgres",
        },
    )
    POSTGRES_PASSWORD: Optional[SecretStr] = Field(
        default=None,
        json_schema_extra={
            "env": "POSTGRES_PASSWORD",
            "description": "PostgreSQL password",
            "example": "secretpassword",
            "sensitive": True,
        },
    )
    POSTGRES_POOL_SIZE: int = Field(
        default=10,
        ge=1,
        le=100,
        json_schema_extra={
            "env": "POSTGRES_POOL_SIZE",
            "description": "PostgreSQL connection pool minimum size",
            "example": 10,
        },
    )
    POSTGRES_MAX_CONNECTIONS: int = Field(
        default=20,
        ge=1,
        le=200,
        json_schema_extra={
            "env": "POSTGRES_MAX_CONNECTIONS",
            "description": "PostgreSQL connection pool maximum size",
            "example": 20,
        },
    )
    MCP_HOST_ENDPOINT: str = Field(
        default="http://localhost:5001",
        json_schema_extra={
            "env": "MCP_HOST_ENDPOINT",
            "description": "Host endpoint for the MCP server",
            "example": "http://localhost:5001",
        },
    )
    ENVIRONMENT: str = Field(
        default="development",
        json_schema_extra={
            "env": "ENVIRONMENT",
            "description": "Environment for the MCP server",
            "example": "development",
        },
    )
    COMPATIBLE_WITH_CURSOR: bool = Field(
        default=False,
        json_schema_extra={
            "env": "COMPATIBLE_WITH_CURSOR",
            "description": "Whether the MCP server is compatible with Cursor OAuth2 flow",
            "example": True,
        },
    )
    ENABLE_AUTH: bool = Field(
        default=True,
        json_schema_extra={
            "env": "ENABLE_AUTH",
            "description": "Enable authentication for the MCP server",
            "example": "true",
        },
    )

    @field_validator("CORS_ORIGINS", "CORS_METHODS", "CORS_HEADERS", mode="before")
    @classmethod
    def _parse_cors_lists(cls, value: object) -> object:
        """Accept comma-separated or JSON values for the CORS list fields."""
        return parse_cors_list(value)

    @model_validator(mode="after")
    def validate_oauth_scopes(self) -> "Settings":
        """Validate SSO_SCOPES when auth is enabled."""
        validate_sso_scopes(self.ENABLE_AUTH, self.SSO_SCOPES)
        return self

    @cached_property
    def oauth_scopes(self) -> list[str]:
        """Oauth scopes derived from SSO_SCOPES (computed once per Settings instance)."""
        return parse_sso_scopes(self.SSO_SCOPES)


def validate_config(settings: Settings) -> None:
    """Validate configuration settings.

    Field-level constraints (port range, log level, SSO scopes) are enforced
    by pydantic at construction time; this function covers cross-field rules
    and emits warnings for optional credentials.

    Args:
        settings: Settings instance to validate.

    Raises:
        ValueError: If required configuration is missing or invalid.
    """
    # Validate transport protocol. MCP_TRANSPORT_PROTOCOL is a Literal, so an
    # invalid *env* value is already rejected at construction; this second
    # check covers attributes assigned after construction (tests, callers
    # building a Settings by hand).
    valid_transport_protocols = ["streamable-http", "sse", "http", "stdio"]
    if settings.MCP_TRANSPORT_PROTOCOL not in valid_transport_protocols:
        raise ValueError(
            f"MCP_TRANSPORT_PROTOCOL must be one of {valid_transport_protocols}, got {settings.MCP_TRANSPORT_PROTOCOL}"
        )

    # HTTPS needs both files; a lone keyfile or certfile is silently dropped
    # by the uvicorn wiring in main.py, so fail fast instead.
    if bool(settings.MCP_SSL_KEYFILE) != bool(settings.MCP_SSL_CERTFILE):
        raise ValueError(
            "MCP_SSL_KEYFILE and MCP_SSL_CERTFILE must be set together "
            "(or both left unset) to enable HTTPS"
        )

    # Per the CORS spec, browsers reject Access-Control-Allow-Origin:* on
    # credentialed requests.
    if settings.CORS_CREDENTIALS and "*" in settings.CORS_ORIGINS:
        raise ValueError(
            "CORS_CREDENTIALS cannot be enabled with wildcard CORS_ORIGINS: "
            "browsers reject Access-Control-Allow-Origin:* on credentialed requests. "
            "Set explicit origins in CORS_ORIGINS or disable CORS_CREDENTIALS."
        )

    # USE_EXTERNAL_BROWSER_AUTH caches one browser-obtained OAuth token
    # process-wide (LocalDevelopmentAuthorizationMiddleware) and auto-attaches
    # it to every subsequent tools/call request, regardless of caller. That is
    # only safe for a single local developer talking to their own server, so
    # refuse to start if the server would actually be reachable from beyond
    # localhost with this mode on.
    loopback_hosts = {"localhost", "127.0.0.1", "::1"}
    if settings.USE_EXTERNAL_BROWSER_AUTH and settings.MCP_HOST not in loopback_hosts:
        raise ValueError(
            "USE_EXTERNAL_BROWSER_AUTH=True requires MCP_HOST to be localhost/"
            f"127.0.0.1/::1 (got {settings.MCP_HOST!r}): this mode shares one "
            "cached OAuth token across every caller and must never be exposed "
            "beyond a single local developer's machine. Set MCP_HOST to a "
            "loopback address, or disable USE_EXTERNAL_BROWSER_AUTH and use "
            "production auth instead."
        )

    # Warn (don't fail) when Légifrance/Judilibre credentials are missing:
    # the server starts fine, but the PISTE/Judilibre tools would fail
    # lazily at call time with a generic error.
    if not settings.LEGIFRANCE_OAUTH_ID or not secret_is_set(
        settings.LEGIFRANCE_OAUTH_SECRET
    ):
        logger.warning(
            "LEGIFRANCE_OAUTH_ID / LEGIFRANCE_OAUTH_SECRET are not set: "
            "Légifrance/Judilibre tools will fail at call time. "
            "See README.md for how to obtain PISTE credentials."
        )
    if not secret_is_set(settings.JUDILIBRE_API_KEY):
        logger.warning(
            "JUDILIBRE_API_KEY is not set: "
            "rechercher_jurisprudence_judilibre will fail at call time."
        )


# Create config instance without validation (validation happens in main.py)
settings = Settings()
