"""Tests for the settings module."""

import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

import pytest
from pydantic import SecretStr, ValidationError

import legifrance_mcp.src.settings as settings_module
from legifrance_mcp.src.settings import (
    Settings,
    parse_sso_scopes,
    repo_root,
    resolve_dotenv_path,
    validate_config,
)


class TestSettings:
    """Test the Settings class."""

    def test_default_settings(self, monkeypatch):
        """Test that default settings are correct.

        Isolated from ambient config: the repo's .env is loaded into
        os.environ at settings import time, and exported vars always win
        over field defaults -- a developer running stdio transports locally
        would otherwise fail this test (#33).
        """
        # Arrange
        for key in (
            "MCP_HOST",
            "MCP_TRANSPORT_PROTOCOL",
            "PYTHON_LOG_LEVEL",
            "MCP_SSL_KEYFILE",
            "MCP_SSL_CERTFILE",
        ):
            monkeypatch.delenv(key, raising=False)

        # Act
        settings = Settings()

        # Assert
        assert settings.MCP_HOST == "localhost"
        assert settings.MCP_TRANSPORT_PROTOCOL == "http"
        assert settings.PYTHON_LOG_LEVEL == "INFO"
        assert settings.MCP_SSL_KEYFILE is None
        assert settings.MCP_SSL_CERTFILE is None

    def test_custom_settings_from_env(self):
        """Test that settings can be overridden from environment variables."""
        # Arrange
        env_vars = {
            "MCP_HOST": "localhost",
            "MCP_PORT": "8080",
            "MCP_TRANSPORT_PROTOCOL": "streamable-http",
            "PYTHON_LOG_LEVEL": "DEBUG",
            "MCP_SSL_KEYFILE": "/path/to/key.pem",
            "MCP_SSL_CERTFILE": "/path/to/cert.pem",
        }

        # Act
        with patch.dict(os.environ, env_vars):
            settings = Settings()

        # Assert
        assert settings.MCP_HOST == "localhost"
        assert settings.MCP_PORT == 8080
        assert settings.MCP_TRANSPORT_PROTOCOL == "streamable-http"
        assert settings.PYTHON_LOG_LEVEL == "DEBUG"
        assert settings.MCP_SSL_KEYFILE == "/path/to/key.pem"
        assert settings.MCP_SSL_CERTFILE == "/path/to/cert.pem"

    def test_port_validation(self):
        """MCP_PORT is constrained to 1024-65535 at construction (#32)."""
        assert 1024 <= Settings().MCP_PORT <= 65535
        with pytest.raises(ValidationError):
            Settings(MCP_PORT=1023)
        with pytest.raises(ValidationError):
            Settings(MCP_PORT=65536)
        assert Settings(MCP_PORT=1024).MCP_PORT == 1024
        assert Settings(MCP_PORT=65535).MCP_PORT == 65535

    def test_log_level_validation(self):
        """PYTHON_LOG_LEVEL is a Literal: valid levels parse, others fail (#32)."""
        valid_levels = ["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"]

        for level in valid_levels:
            with patch.dict(os.environ, {"PYTHON_LOG_LEVEL": level}):
                settings = Settings()
                assert settings.PYTHON_LOG_LEVEL == level

        with patch.dict(os.environ, {"PYTHON_LOG_LEVEL": "VERBOSE"}):
            with pytest.raises(ValidationError):
                Settings()

    def test_transport_protocol_validation(self):
        """Test transport protocol validation."""
        # Arrange
        valid_protocols = ["streamable-http", "sse", "http"]

        # Act & Assert
        for protocol in valid_protocols:
            with patch.dict(os.environ, {"MCP_TRANSPORT_PROTOCOL": protocol}):
                settings = Settings()
                assert settings.MCP_TRANSPORT_PROTOCOL in valid_protocols

    def test_settings_immutability(self):
        """Test that settings are properly configured."""
        # Arrange
        settings = Settings()

        # Act & Assert
        # Settings should be accessible and have the expected attributes
        assert hasattr(settings, "MCP_HOST")
        assert hasattr(settings, "MCP_PORT")
        assert hasattr(settings, "MCP_TRANSPORT_PROTOCOL")
        assert hasattr(settings, "PYTHON_LOG_LEVEL")

    def test_parse_sso_scopes(self):
        """Comma-separated scopes strip whitespace and skip empties."""
        assert parse_sso_scopes("email, openid , profile") == [
            "email",
            "openid",
            "profile",
        ]
        assert parse_sso_scopes("") == []
        assert parse_sso_scopes("  ,  , ") == []

    def test_oauth_scopes_default(self):
        """oauth_scopes matches SSO_SCOPES when set to the field default."""
        default = Settings.model_fields["SSO_SCOPES"].default
        with patch.dict(os.environ, {"SSO_SCOPES": default}):
            settings = Settings()
        assert settings.oauth_scopes == parse_sso_scopes(default)

    def test_oauth_scopes_from_env(self):
        """oauth_scopes reflects SSO_SCOPES from environment."""
        with patch.dict(os.environ, {"SSO_SCOPES": "a,b,c"}):
            settings = Settings()
        assert settings.oauth_scopes == ["a", "b", "c"]

    def test_oauth_scopes_cached_per_instance(self):
        """oauth_scopes is computed once per Settings instance."""
        default = Settings.model_fields["SSO_SCOPES"].default
        with patch.dict(os.environ, {"SSO_SCOPES": default}):
            settings = Settings()
        first = settings.oauth_scopes
        second = settings.oauth_scopes
        assert first is second

    def test_repr_masks_secrets(self):
        """Secret fields must be masked in repr, not shown in plaintext."""
        settings = Settings(
            SSO_CLIENT_SECRET=SecretStr("sso-secret-value"),
            LEGIFRANCE_OAUTH_SECRET=SecretStr("piste-secret-value"),
            POSTGRES_PASSWORD=SecretStr("db-secret-value"),
        )

        dumped = repr(settings)
        assert "sso-secret-value" not in dumped
        assert "piste-secret-value" not in dumped
        assert "db-secret-value" not in dumped
        assert "********" in dumped

    def test_model_validator_rejects_empty_scopes_when_auth_enabled(self):
        """Settings init fails if auth is enabled with empty SSO_SCOPES."""
        with patch.dict(os.environ, {"ENABLE_AUTH": "true", "SSO_SCOPES": ""}):
            with pytest.raises(
                ValidationError, match="SSO_SCOPES must contain at least one"
            ):
                Settings()

    def test_model_validator_allows_empty_scopes_when_auth_disabled(self):
        """Settings init allows empty SSO_SCOPES when auth is disabled."""
        with patch.dict(os.environ, {"ENABLE_AUTH": "false", "SSO_SCOPES": ""}):
            settings = Settings()
        assert settings.ENABLE_AUTH is False
        assert settings.oauth_scopes == []

    def test_model_validator_rejects_whitespace_only_scopes_when_auth_enabled(self):
        """Whitespace-only SSO_SCOPES fails at construction, like empty scopes."""
        with pytest.raises(
            ValidationError, match="SSO_SCOPES must contain at least one"
        ):
            Settings(ENABLE_AUTH=True, SSO_SCOPES="  ,  ,  ")


class TestValidateConfig:
    """Test the validate_config function."""

    def test_valid_config(self):
        """Test validation with valid configuration."""
        # Arrange
        settings = Settings()

        # Act & Assert
        # Should not raise any exception
        validate_config(settings)

    def test_invalid_transport_protocol(self):
        """Test validation with invalid transport protocol."""
        # Arrange
        settings = Settings()
        settings.MCP_TRANSPORT_PROTOCOL = "invalid"

        # Act & Assert
        with pytest.raises(ValueError, match="MCP_TRANSPORT_PROTOCOL must be one of"):
            validate_config(settings)

    def test_valid_transport_protocols(self):
        """Test all valid transport protocols pass validation."""
        # Arrange
        valid_protocols = ["streamable-http", "sse", "http"]

        # Act & Assert
        for protocol in valid_protocols:
            settings = Settings()
            settings.MCP_TRANSPORT_PROTOCOL = protocol
            validate_config(settings)  # Should not raise

    def test_ssl_pair_both_set_passes(self):
        """SSL with both keyfile and certfile passes validation (#32)."""
        settings = Settings(
            MCP_SSL_KEYFILE="/path/to/key.pem", MCP_SSL_CERTFILE="/path/to/cert.pem"
        )
        validate_config(settings)  # Should not raise

    def test_ssl_keyfile_without_certfile_rejected(self):
        """A lone MCP_SSL_KEYFILE fails validation instead of being dropped (#32)."""
        settings = Settings(MCP_SSL_KEYFILE="/path/to/key.pem")
        with pytest.raises(
            ValueError,
            match="MCP_SSL_KEYFILE and MCP_SSL_CERTFILE must be set together",
        ):
            validate_config(settings)

    def test_ssl_certfile_without_keyfile_rejected(self):
        """A lone MCP_SSL_CERTFILE fails validation instead of being dropped (#32)."""
        settings = Settings(MCP_SSL_CERTFILE="/path/to/cert.pem")
        with pytest.raises(
            ValueError,
            match="MCP_SSL_KEYFILE and MCP_SSL_CERTFILE must be set together",
        ):
            validate_config(settings)

    def test_wildcard_origins_with_credentials_rejected(self):
        """Wildcard origins + credentials is rejected per the CORS spec (#32)."""
        settings = Settings(CORS_ORIGINS=["*"], CORS_CREDENTIALS=True)
        with pytest.raises(
            ValueError,
            match="CORS_CREDENTIALS cannot be enabled with wildcard CORS_ORIGINS",
        ):
            validate_config(settings)

    def test_explicit_origins_with_credentials_pass(self):
        """Explicit origins + credentials passes validation (#32)."""
        settings = Settings(
            CORS_ORIGINS=["https://app.example.com"], CORS_CREDENTIALS=True
        )
        validate_config(settings)  # Should not raise

    def test_wildcard_origins_without_credentials_pass(self):
        """Wildcard origins without credentials passes validation (#32)."""
        settings = Settings(CORS_ORIGINS=["*"], CORS_CREDENTIALS=False)
        validate_config(settings)  # Should not raise

    def test_warns_when_piste_credentials_missing(self):
        """validate_config warns when PISTE OAuth credentials are absent."""
        settings = Settings(
            LEGIFRANCE_OAUTH_ID=None,
            LEGIFRANCE_OAUTH_SECRET=None,
            JUDILIBRE_API_KEY=None,
        )
        with patch("legifrance_mcp.src.settings.logger") as mock_logger:
            validate_config(settings)

        warnings = [str(c) for c in mock_logger.warning.call_args_list]
        assert any("LEGIFRANCE_OAUTH_ID" in w for w in warnings)
        assert any("JUDILIBRE_API_KEY" in w for w in warnings)

    def test_no_warning_when_credentials_present(self):
        """validate_config stays quiet when all credentials are configured."""
        settings = Settings(
            LEGIFRANCE_OAUTH_ID="an-id",
            LEGIFRANCE_OAUTH_SECRET=SecretStr("a-secret"),
            JUDILIBRE_API_KEY="a-key",
        )
        with patch("legifrance_mcp.src.settings.logger") as mock_logger:
            validate_config(settings)

        mock_logger.warning.assert_not_called()


class TestDotenvAnchoring:
    """settings.py must find the repo .env regardless of the process CWD
    (issue #33): stdio clients spawn the server with the *client's* CWD,
    so python-dotenv's default CWD-based resolution never finds it."""

    def test_prefers_repo_root_env(self, tmp_path, monkeypatch):
        fake_root = tmp_path / "repo"
        fake_root.mkdir()
        (fake_root / ".env").write_text("MCP_HOST=from-repo-root\n")
        elsewhere = tmp_path / "elsewhere"
        elsewhere.mkdir()
        (elsewhere / ".env").write_text("MCP_HOST=from-cwd\n")

        monkeypatch.setattr(settings_module, "repo_root", lambda: fake_root)
        monkeypatch.chdir(elsewhere)

        assert resolve_dotenv_path() == fake_root / ".env"

    def test_falls_back_to_cwd_without_repo_env(self, tmp_path, monkeypatch):
        empty_root = tmp_path / "empty"
        empty_root.mkdir()

        monkeypatch.setattr(settings_module, "repo_root", lambda: empty_root)
        monkeypatch.chdir(tmp_path)

        assert resolve_dotenv_path() == tmp_path / ".env"

    def test_real_repo_env_found_from_foreign_cwd(self, tmp_path):
        """End-to-end acceptance (#33): a subprocess launched from an
        unrelated CWD still resolves the repo's .env."""
        repo_env = repo_root() / ".env"
        code = (
            "from legifrance_mcp.src.settings import resolve_dotenv_path;"
            "print(resolve_dotenv_path())"
        )
        proc = subprocess.run(
            [sys.executable, "-c", code],
            cwd=tmp_path,
            capture_output=True,
            text=True,
            timeout=60,
        )
        assert proc.returncode == 0, proc.stderr
        resolved = Path(proc.stdout.strip())
        if repo_env.is_file():
            assert resolved == repo_env
        else:
            # No .env at the repo root (e.g. CI checkout): CWD fallback.
            assert resolved == tmp_path / ".env"
