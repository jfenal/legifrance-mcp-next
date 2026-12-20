"""Tests for the main module."""

import asyncio
import json
import os
import sys
from unittest.mock import Mock, patch

import pytest

from legifrance_mcp.src.main import (
    handle_startup_error,
    main,
    run,
    validate_config,
)


class TestValidateConfig:
    """Test the validate_config function."""

    @patch("legifrance_mcp.src.main.validate_config_func")
    @patch("legifrance_mcp.src.main.logger")
    def test_validate_config_success(self, mock_logger, mock_validate_func):
        """Test successful configuration validation."""
        # Arrange
        mock_settings = Mock()
        mock_settings.MCP_HOST = "0.0.0.0"

        # Act
        validate_config()

        # Assert
        mock_validate_func.assert_called_once()
        mock_logger.info.assert_called_with("Configuration validation passed")

    @patch("legifrance_mcp.src.main.validate_config_func")
    @patch("legifrance_mcp.src.main.logger")
    def test_validate_config_validation_error(self, mock_logger, mock_validate_func):
        """Test validation error handling."""
        # Arrange
        mock_validate_func.side_effect = ValueError("Test validation error")

        # Act & Assert
        with pytest.raises(ValueError, match="Configuration validation failed"):
            validate_config()

    @patch("legifrance_mcp.src.main.validate_config_func")
    @patch("legifrance_mcp.src.main.logger")
    def test_validate_config_attribute_error(self, mock_logger, mock_validate_func):
        """Test attribute error handling."""
        # Arrange
        mock_validate_func.side_effect = AttributeError("Test attribute error")

        # Act & Assert
        with pytest.raises(
            RuntimeError, match="Configuration object is not properly initialized"
        ):
            validate_config()


class TestHandleStartupError:
    """Test the handle_startup_error function."""

    @patch("legifrance_mcp.src.main.logger")
    @patch("legifrance_mcp.src.main.sys")
    def test_handle_startup_error_value_error(self, mock_sys, mock_logger):
        """Test handling of ValueError."""
        # Arrange
        error = ValueError("Test value error")

        # Act
        # Since the function always raises SystemExit, we need to handle it
        try:
            handle_startup_error(error, "test context")
        except SystemExit:
            pass  # Expected behavior

        # Assert
        mock_logger.critical.assert_called_with(
            "Configuration error during test context: Test value error"
        )
        mock_sys.exit.assert_called_with(1)

    @patch("legifrance_mcp.src.main.logger")
    @patch("legifrance_mcp.src.main.sys")
    def test_handle_startup_error_permission_error(self, mock_sys, mock_logger):
        """Test handling of PermissionError."""
        # Arrange
        error = PermissionError("Test permission error")

        # Act
        try:
            handle_startup_error(error, "test context")
        except SystemExit:
            pass  # Expected behavior

        # Assert
        mock_logger.critical.assert_called_with(
            "Permission error during test context: Test permission error"
        )
        mock_sys.exit.assert_called_with(1)

    @patch("legifrance_mcp.src.main.logger")
    @patch("legifrance_mcp.src.main.sys")
    def test_handle_startup_error_connection_error(self, mock_sys, mock_logger):
        """Test handling of ConnectionError."""
        # Arrange
        error = ConnectionError("Test connection error")

        # Act
        try:
            handle_startup_error(error, "test context")
        except SystemExit:
            pass  # Expected behavior

        # Assert
        mock_logger.critical.assert_called_with(
            "Connection error during test context: Test connection error"
        )
        mock_sys.exit.assert_called_with(1)

    @patch("legifrance_mcp.src.main.logger")
    @patch("legifrance_mcp.src.main.sys")
    def test_handle_startup_error_generic_error(self, mock_sys, mock_logger):
        """Test handling of generic exceptions."""
        # Arrange
        error = Exception("Test generic error")

        # Act
        try:
            handle_startup_error(error, "test context")
        except SystemExit:
            pass  # Expected behavior

        # Assert
        # The actual implementation includes exc_info=True
        mock_logger.critical.assert_called_with(
            "Unexpected error during test context: Test generic error", exc_info=True
        )
        mock_sys.exit.assert_called_with(1)

    @patch("legifrance_mcp.src.main.logger")
    @patch("legifrance_mcp.src.main.sys")
    def test_handle_startup_error_default_context(self, mock_sys, mock_logger):
        """Test handling with default context."""
        # Arrange
        error = ValueError("Test error")

        # Act
        try:
            handle_startup_error(error)
        except SystemExit:
            pass  # Expected behavior

        # Assert
        # The actual implementation might not include exc_info=True for this case
        mock_logger.critical.assert_called_with(
            "Configuration error during server startup: Test error"
        )


class TestMain:
    """Test the main function."""

    @patch("legifrance_mcp.src.main.setup_logging")
    @patch("legifrance_mcp.src.main.validate_config")
    @patch("legifrance_mcp.src.main.logger")
    @patch("legifrance_mcp.src.main.uvicorn")
    def test_main_success(self, mock_uvicorn, mock_logger, mock_validate, mock_setup):
        """Test successful main execution."""
        # Arrange
        mock_settings = Mock()
        mock_settings.MCP_HOST = "0.0.0.0"
        mock_settings.MCP_PORT = 4000
        mock_settings.MCP_TRANSPORT_PROTOCOL = "streamable-http"
        mock_settings.MCP_SSL_KEYFILE = None
        mock_settings.MCP_SSL_CERTFILE = None
        # Real values, not Mock auto-attributes: main() feeds these to
        # get_uvicorn_log_config(), which Path()-converts LOG_FILE_PATH.
        mock_settings.PYTHON_LOG_LEVEL = "INFO"
        mock_settings.LOG_FILE_PATH = None

        with patch("legifrance_mcp.src.main.settings", mock_settings):
            # Act
            main()

            # Assert
            mock_validate.assert_called_once()
            mock_logger.info.assert_called()
            mock_uvicorn.run.assert_called_once()

    @patch("legifrance_mcp.src.mcp.LegifranceMCPServer")
    @patch("legifrance_mcp.src.main.setup_logging")
    @patch("legifrance_mcp.src.main.validate_config")
    @patch("legifrance_mcp.src.main.logger")
    @patch("legifrance_mcp.src.main.uvicorn")
    def test_main_stdio_transport_runs_fastmcp_directly(
        self, mock_uvicorn, mock_logger, mock_validate, mock_setup, mock_server_cls
    ):
        """stdio must never reach uvicorn.run() -- it's a different, local-
        process transport entirely (Claude Desktop and friends). It must
        also not import api.py (the FastAPI/OAuth app), which would drag in
        SESSION_SECRET requirements stdio deployments don't have (#29)."""
        mock_settings = Mock()
        mock_settings.MCP_TRANSPORT_PROTOCOL = "stdio"

        with patch("legifrance_mcp.src.main.settings", mock_settings):
            main()

        mock_server_cls.return_value.mcp.run.assert_called_once_with(transport="stdio")
        mock_uvicorn.run.assert_not_called()

    @patch("legifrance_mcp.src.main.setup_logging")
    @patch("legifrance_mcp.src.main.validate_config")
    @patch("legifrance_mcp.src.main.logger")
    @patch("legifrance_mcp.src.main.uvicorn")
    def test_main_with_ssl(self, mock_uvicorn, mock_logger, mock_validate, mock_setup):
        """Test main execution with SSL configuration."""
        # Arrange
        mock_settings = Mock()
        mock_settings.MCP_HOST = "0.0.0.0"
        mock_settings.MCP_PORT = 4000
        mock_settings.MCP_TRANSPORT_PROTOCOL = "streamable-http"
        mock_settings.MCP_SSL_KEYFILE = "/path/to/key.pem"
        mock_settings.MCP_SSL_CERTFILE = "/path/to/cert.pem"
        mock_settings.PYTHON_LOG_LEVEL = "INFO"
        mock_settings.LOG_FILE_PATH = None

        with patch("legifrance_mcp.src.main.settings", mock_settings):
            # Act
            main()

            # Assert
            mock_uvicorn.run.assert_called_once()
            call_args = mock_uvicorn.run.call_args
            assert call_args[1]["ssl_keyfile"] == "/path/to/key.pem"
            assert call_args[1]["ssl_certfile"] == "/path/to/cert.pem"

    @patch("legifrance_mcp.src.mcp.LegifranceMCPServer")
    @patch("legifrance_mcp.src.main.setup_logging")
    @patch("legifrance_mcp.src.main.validate_config")
    @patch("legifrance_mcp.src.main.logger")
    def test_main_keyboard_interrupt(
        self, mock_logger, mock_validate, mock_setup, mock_server_cls
    ):
        """A Ctrl-C while the server is running must shut down gracefully
        (no traceback, no error exit code -- main() catches it itself)."""
        mock_server_cls.return_value.mcp.run.side_effect = KeyboardInterrupt()
        mock_settings = Mock()
        mock_settings.MCP_TRANSPORT_PROTOCOL = "stdio"

        with patch("legifrance_mcp.src.main.settings", mock_settings):
            main()  # must not raise

        mock_logger.info.assert_any_call("Received keyboard interrupt, shutting down")
        mock_logger.info.assert_any_call("Legifrance MCP server shutting down")
        mock_logger.critical.assert_not_called()

    @patch("legifrance_mcp.src.main.setup_logging")
    @patch("legifrance_mcp.src.main.validate_config")
    @patch("legifrance_mcp.src.main.handle_startup_error")
    def test_main_exception_handling(
        self, mock_handle_error, mock_validate, mock_setup
    ):
        """Test main execution with exception handling."""
        # Arrange
        test_error = Exception("Test error")
        mock_validate.side_effect = test_error

        # Act
        main()

        # Assert
        mock_handle_error.assert_called_with(test_error, "server startup")

    @patch("legifrance_mcp.src.mcp.LegifranceMCPServer")
    @patch("legifrance_mcp.src.main.setup_logging")
    @patch("legifrance_mcp.src.main.validate_config")
    def test_main_configures_logging_before_validating(
        self, mock_validate, mock_setup, mock_server_cls
    ):
        """setup_logging() must run first, from settings, before anything
        logs (issue #33): import-time default configuration must not be
        latched in, and PYTHON_LOG_LEVEL/LOG_FILE_PATH must reach it."""
        calls = []
        mock_setup.side_effect = lambda *a, **k: calls.append("setup")
        mock_validate.side_effect = lambda: calls.append("validate")

        mock_settings = Mock()
        mock_settings.MCP_TRANSPORT_PROTOCOL = "stdio"
        mock_settings.PYTHON_LOG_LEVEL = "DEBUG"
        mock_settings.LOG_FILE_PATH = None

        with patch("legifrance_mcp.src.main.settings", mock_settings):
            main()

        mock_setup.assert_called_once_with("DEBUG", log_file=None)
        assert calls == ["setup", "validate"]


class TestRun:
    """Test the run function."""

    @patch("legifrance_mcp.src.main.main")
    @patch("legifrance_mcp.src.main.logger")
    @patch("legifrance_mcp.src.main.sys")
    def test_run_success(self, mock_sys, mock_logger, mock_main):
        """Test successful run execution."""
        # Act
        run()

        # Assert
        mock_main.assert_called_once()

    @patch("legifrance_mcp.src.main.main")
    @patch("legifrance_mcp.src.main.logger")
    @patch("legifrance_mcp.src.main.sys")
    def test_run_generic_exception(self, mock_sys, mock_logger, mock_main):
        """Test run execution with generic exception."""
        # Arrange
        test_error = Exception("Test error")
        mock_main.side_effect = test_error

        # Act
        try:
            run()
        except SystemExit:
            pass  # Expected behavior

        # Assert
        mock_logger.error.assert_called()
        mock_sys.exit.assert_called_with(1)


class TestStdioProductionStartup:
    """Regression tests for issue #29.

    main.py used to import api.py unconditionally at module load. Importing
    api.py builds the FastAPI app, including its session middleware, which
    raises ValueError when ENVIRONMENT=production and SESSION_SECRET is
    unset -- so stdio-only deployments (the primary documented setup:
    Claude Desktop, Cursor, ...) could never start in production, even
    though they never serve HTTP.
    """

    async def test_stdio_starts_in_production_without_session_secret(self, tmp_path):
        """A stdio server in ENVIRONMENT=production must start and answer an
        MCP initialize request even with no SESSION_SECRET configured."""
        env = {
            **os.environ,
            "MCP_TRANSPORT_PROTOCOL": "stdio",
            "ENABLE_AUTH": "False",
            "ENVIRONMENT": "production",
            "LOG_FILE_PATH": str(tmp_path / "server.log"),
        }
        # Belt and braces: even if the ambient shell exported one, this test
        # must exercise the no-secret path (the repo .env does not define
        # SESSION_SECRET, and load_dotenv() never overrides real env vars).
        env.pop("SESSION_SECRET", None)

        proc = await asyncio.create_subprocess_exec(
            sys.executable,
            "-m",
            "legifrance_mcp.src.main",
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=env,
        )
        stdin, stdout = proc.stdin, proc.stdout
        assert stdin is not None and stdout is not None

        try:
            stdin.write(
                json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "id": 1,
                        "method": "initialize",
                        "params": {
                            "protocolVersion": "2024-11-05",
                            "capabilities": {},
                            "clientInfo": {"name": "test", "version": "0"},
                        },
                    }
                ).encode()
                + b"\n"
            )
            await stdin.drain()

            # On the #29 regression the process dies at import time with a
            # SESSION_SECRET ValueError, so readline() hits EOF immediately.
            line = await asyncio.wait_for(stdout.readline(), timeout=15)
            assert line, (
                "server died before responding -- stdio startup must not "
                "require the HTTP app's SESSION_SECRET"
            )
            response = json.loads(line)
            assert response["jsonrpc"] == "2.0"
            assert "result" in response
            assert proc.returncode is None  # still serving
        finally:
            if proc.returncode is None:
                proc.terminate()
                try:
                    await asyncio.wait_for(proc.wait(), timeout=5)
                except asyncio.TimeoutError:
                    proc.kill()
