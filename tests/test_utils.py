"""Tests for the utils module."""

import logging
import sys
from unittest.mock import Mock, patch

import pytest

from legifrance_mcp.utils.pylogger import (
    HTTP_CLIENT_LOGGERS,
    MCP_LOGGERS,
    THIRD_PARTY_LOGGERS,
    _clear_handlers,
    _configure_third_party_loggers,
    _setup_logger,
    force_reconfigure_all_loggers,
    get_python_logger,
    get_uvicorn_log_config,
    setup_logging,
)
from legifrance_mcp.utils.redaction import TOOL_NAMES, RedactFilter, redact_event


@pytest.fixture
def clean_root_logger():
    """Isolate root logger handler state across tests.

    get_python_logger()/force_reconfigure_all_loggers() mutate the real
    root logger (handlers, level) as a side effect -- without this, a
    test that attaches a stderr/file handler would leak it into every
    test that runs afterward in the same process.
    """
    import legifrance_mcp.utils.pylogger as pylogger_module

    root = logging.getLogger()
    saved_handlers = list(root.handlers)
    saved_level = root.level
    saved_configured = pylogger_module._LOGGING_CONFIGURED
    pylogger_module._LOGGING_CONFIGURED = False
    root.handlers.clear()

    yield

    root.handlers.clear()
    root.handlers.extend(saved_handlers)
    root.setLevel(saved_level)
    pylogger_module._LOGGING_CONFIGURED = saved_configured


class TestPyloggerStreamSeparation:
    """stdout is the JSON-RPC channel under stdio transport -- application
    logging must never write there, only to stderr (and optionally a file).
    See https://github.com/jfenal/legifrance-mcp-next/issues/16.
    """

    def test_logs_go_to_stderr_not_stdout(self, clean_root_logger, capsys):
        force_reconfigure_all_loggers("INFO")
        logging.getLogger("legifrance_mcp.test_stream_separation").info("hello")

        captured = capsys.readouterr()
        assert "hello" not in captured.out
        assert "hello" in captured.err

    def test_root_logger_has_no_stdout_handler(self, clean_root_logger):
        force_reconfigure_all_loggers("INFO")

        for handler in logging.getLogger().handlers:
            stream = getattr(handler, "stream", None)
            assert stream is not sys.stdout

    def test_log_file_option_writes_to_configured_path(
        self, clean_root_logger, tmp_path
    ):
        log_file = tmp_path / "legifrance-mcp.log"

        force_reconfigure_all_loggers("INFO", log_file=log_file)
        logging.getLogger("legifrance_mcp.test_file_logging").warning(
            "file test message"
        )

        assert log_file.exists()
        assert "file test message" in log_file.read_text()

    def test_log_file_captures_debug_even_when_console_level_is_info(
        self, clean_root_logger, tmp_path, capsys
    ):
        log_file = tmp_path / "legifrance-mcp.log"

        force_reconfigure_all_loggers("INFO", log_file=log_file)
        logging.getLogger("legifrance_mcp.test_file_debug").debug("debug detail")

        captured = capsys.readouterr()
        assert "debug detail" not in captured.err  # console stays at INFO
        assert "debug detail" in log_file.read_text()  # file keeps full detail

    def test_no_log_file_by_default(self, clean_root_logger):
        force_reconfigure_all_loggers("INFO")

        file_handlers = [
            h
            for h in logging.getLogger().handlers
            if isinstance(h, logging.FileHandler)
        ]
        assert file_handlers == []


class TestLoggingSetup:
    """setup_logging() is the single explicit configuration point (issue #33):
    the entry point calls it from settings before anything logs, so
    PYTHON_LOG_LEVEL/LOG_FILE_PATH always take effect and import-time
    default configuration is superseded rather than latched in."""

    def test_setup_logging_applies_level_to_console_handler(self, clean_root_logger):
        setup_logging("DEBUG")
        root = logging.getLogger()
        console = [h for h in root.handlers if isinstance(h, logging.StreamHandler)]
        assert console, "setup_logging must attach a stderr console handler"
        assert console[0].level == logging.DEBUG

    def test_setup_logging_level_is_case_insensitive(self, clean_root_logger):
        setup_logging("debug")
        root = logging.getLogger()
        console = [h for h in root.handlers if isinstance(h, logging.StreamHandler)]
        assert console[0].level == logging.DEBUG

    def test_setup_logging_returns_usable_logger(self, clean_root_logger):
        logger = setup_logging("INFO")
        assert hasattr(logger, "info")
        logger.info("setup_logging smoke test")  # must not raise

    def test_root_handlers_carry_a_redact_filter(self, clean_root_logger):
        """Every root handler carries the stdlib redaction filter (#63)."""
        setup_logging("INFO")
        root = logging.getLogger()
        assert root.handlers
        for handler in root.handlers:
            assert any(isinstance(f, RedactFilter) for f in handler.filters), (
                f"{handler!r} must carry a RedactFilter"
            )

    def test_redacts_plain_stdlib_records(self, clean_root_logger, tmp_path):
        """Third-party loggers bypass the structlog chain, so the root handler
        filter is what stops a library's token/PII reaching the log file (#63).
        """
        log_file = tmp_path / "server.log"
        setup_logging("INFO", log_file=log_file)

        logging.getLogger("httpx").info(
            "request to /v1/search?id=1a2B3c4D5e6F7g8H9i0J1k2L3m4N for a@b.example"
        )

        contents = log_file.read_text()
        assert "1a2B3c4D5e6F7g8H9i0J1k2L3m4N" not in contents
        assert "a@b.example" not in contents
        assert "[redacted-id]" in contents
        assert "[redacted-email]" in contents

    def test_setup_logging_creates_missing_log_file_parents(
        self, clean_root_logger, tmp_path
    ):
        """A LOG_FILE_PATH in a nonexistent dir starts cleanly (#33)."""
        log_file = tmp_path / "deep" / "nested" / "server.log"
        setup_logging("INFO", log_file=log_file)

        assert log_file.parent.is_dir()
        logging.getLogger("legifrance_mcp.test_mkdir").info("after setup")
        assert log_file.is_file()

    def test_setup_logging_friendly_error_when_parents_unusable(
        self, clean_root_logger, tmp_path
    ):
        blocker = tmp_path / "blocker"
        blocker.write_text("not a directory")
        with pytest.raises(ValueError, match="LOG_FILE_PATH"):
            setup_logging("INFO", log_file=blocker / "server.log")

    def test_get_python_logger_falls_back_to_setup_when_unconfigured(
        self, clean_root_logger
    ):
        """get_python_logger() auto-configures with its arguments the first
        time -- the library-import fallback (the entry point calls
        setup_logging() instead, which always wins)."""
        get_python_logger("ERROR")
        root = logging.getLogger()
        console = [h for h in root.handlers if isinstance(h, logging.StreamHandler)]
        assert console[0].level == logging.ERROR

    def test_uvicorn_log_config_creates_log_file_parents(self, tmp_path):
        log_file = tmp_path / "deep" / "uvicorn.log"
        get_uvicorn_log_config(log_file=log_file)
        assert log_file.parent.is_dir()

    def test_uvicorn_log_config_friendly_error_when_parents_unusable(self, tmp_path):
        blocker = tmp_path / "blocker"
        blocker.write_text("not a directory")
        with pytest.raises(ValueError, match="LOG_FILE_PATH"):
            get_uvicorn_log_config(log_file=blocker / "uvicorn.log")

    def test_uvicorn_access_logger_uses_access_handler(self, tmp_path):
        """The access handler is no longer dead config (#33)."""
        config = get_uvicorn_log_config()
        assert config["loggers"]["uvicorn.access"]["handlers"] == ["access"]

        config = get_uvicorn_log_config(log_file=tmp_path / "u.log")
        assert config["loggers"]["uvicorn.access"]["handlers"] == ["access", "file"]

    def test_uvicorn_base_loggers_use_default_handler(self):
        config = get_uvicorn_log_config()
        assert config["loggers"]["uvicorn.error"]["handlers"] == ["default"]
        assert config["loggers"][""]["handlers"] == ["default"]


class TestRedactEventProcessor:
    """redact_event is wired into the structlog processor chain (and the
    uvicorn foreign_pre_chain), so API/OAuth log paths cannot emit
    tokens/PII unredacted (issue #33)."""

    def test_redacts_email_in_message_and_kwargs(self):
        event = {
            "event": "user alice@example.com failed",
            "client": "bob@corp.example",
        }
        redact_event(None, "info", event)
        assert "[redacted-email]" in event["event"]
        assert "alice@example.com" not in event["event"]
        assert event["client"] == "[redacted-email]"

    def test_redacts_long_tokens_but_preserves_tool_names(self):
        event = {
            "event": "Error in rechercher_jurisprudence_judiciaire tool",
            "secret": "ghp_" + "a" * 30,
        }
        redact_event(None, "error", event)
        assert "[redacted-id]" in event["secret"]
        # Tool names are public API surface, indistinguishable from random
        # IDs by shape alone -- they must survive (#33).
        assert event["event"] == "Error in rechercher_jurisprudence_judiciaire tool"

    def test_tool_names_cover_registered_tools(self):
        expected = {
            "rechercher_code",
            "get_article",
            "lister_articles",
            "rechercher_dans_plusieurs_codes",
            "rechercher_dans_texte_legal",
            "rechercher_jurisprudence_judiciaire",
            "rechercher_jurisprudence_administrative",
            "rechercher_jurisprudence_judilibre",
            "get_text_history",
            "legifrance_feedback",
        }
        assert TOOL_NAMES == expected

    def test_redacts_paths(self):
        event = {"event": "cannot read /home/alice/secrets/creds.txt"}
        redact_event(None, "error", event)
        assert "[redacted-path]" in event["event"]

    def test_non_string_values_untouched(self):
        event = {
            "event": "ok",
            "status": 401,
            "active": True,
            "data": None,
            "counts": [1, 2],
        }
        redact_event(None, "info", event)
        assert event["status"] == 401
        assert event["active"] is True
        assert event["data"] is None
        assert event["counts"] == [1, 2]

    def test_wired_into_structlog_processors(self):
        with (
            patch("legifrance_mcp.utils.pylogger.structlog") as mock_structlog,
            patch("legifrance_mcp.utils.pylogger._LOGGING_CONFIGURED", False),
        ):
            get_python_logger()
        processors = mock_structlog.configure.call_args[1]["processors"]
        assert redact_event in processors

    def test_wired_into_uvicorn_foreign_pre_chain(self):
        config = get_uvicorn_log_config()
        chain = config["formatters"]["default"]["foreign_pre_chain"]
        assert redact_event in chain


class TestPylogger:
    """Test the pylogger utility."""

    def test_get_python_logger_default(self):
        """Test getting logger with default configuration."""
        # Act
        logger = get_python_logger()

        # Assert
        assert logger is not None
        assert hasattr(logger, "info")
        assert hasattr(logger, "error")
        assert hasattr(logger, "warning")
        assert hasattr(logger, "debug")
        assert hasattr(logger, "critical")

    def test_get_python_logger_custom_level(self):
        """Test getting logger with custom log level."""
        # Arrange
        custom_level = "DEBUG"

        # Act
        logger = get_python_logger(custom_level)

        # Assert
        assert logger is not None
        assert hasattr(logger, "info")
        assert hasattr(logger, "error")
        assert hasattr(logger, "warning")
        assert hasattr(logger, "debug")
        assert hasattr(logger, "critical")

    def test_get_python_logger_case_insensitive(self):
        """Test that log level is converted to uppercase."""
        # Arrange
        test_levels = ["info", "INFO", "Info", "iNfO"]

        for level in test_levels:
            # Act
            logger = get_python_logger(level)

            # Assert
            assert logger is not None
            assert hasattr(logger, "info")

    def test_get_python_logger_valid_levels(self):
        """Test logger creation with all valid log levels."""
        # Arrange
        valid_levels = ["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"]

        for level in valid_levels:
            # Act
            logger = get_python_logger(level)

            # Assert
            assert logger is not None
            assert hasattr(logger, "info")
            assert hasattr(logger, "error")
            assert hasattr(logger, "warning")
            assert hasattr(logger, "debug")
            assert hasattr(logger, "critical")

    @patch("legifrance_mcp.utils.pylogger.structlog")
    @patch("legifrance_mcp.utils.pylogger._LOGGING_CONFIGURED", False)
    def test_get_python_logger_structlog_configuration(self, mock_structlog):
        """Test that structlog is configured correctly."""
        # Arrange
        mock_structlog.get_logger.return_value = Mock()

        # Act
        with patch("legifrance_mcp.utils.pylogger._LOGGING_CONFIGURED", False):
            get_python_logger()

        # Assert
        mock_structlog.configure.assert_called_once()
        mock_structlog.get_logger.assert_called_once()

    @patch("legifrance_mcp.utils.pylogger.structlog")
    def test_get_python_logger_processors_configuration(self, mock_structlog):
        """Test that structlog processors are configured correctly."""
        # Arrange
        mock_structlog.get_logger.return_value = Mock()

        # Act
        with patch("legifrance_mcp.utils.pylogger._LOGGING_CONFIGURED", False):
            get_python_logger()

        # Assert
        mock_structlog.configure.assert_called_once()
        call_args = mock_structlog.configure.call_args

        # Check that processors list is provided
        assert "processors" in call_args[1]
        processors = call_args[1]["processors"]
        assert isinstance(processors, list)
        assert len(processors) > 0

    @patch("legifrance_mcp.utils.pylogger.structlog")
    def test_get_python_logger_context_class_configuration(self, mock_structlog):
        """Test that context_class is configured correctly."""
        # Arrange
        mock_structlog.get_logger.return_value = Mock()

        # Act
        with patch("legifrance_mcp.utils.pylogger._LOGGING_CONFIGURED", False):
            get_python_logger()

        # Assert
        mock_structlog.configure.assert_called_once()
        call_args = mock_structlog.configure.call_args
        assert call_args[1]["context_class"] is dict

    @patch("legifrance_mcp.utils.pylogger.structlog")
    def test_get_python_logger_logger_factory_configuration(self, mock_structlog):
        """Test that logger_factory is configured correctly."""
        # Arrange
        mock_structlog.get_logger.return_value = Mock()

        # Act
        with patch("legifrance_mcp.utils.pylogger._LOGGING_CONFIGURED", False):
            get_python_logger()

        # Assert
        mock_structlog.configure.assert_called_once()
        call_args = mock_structlog.configure.call_args
        # Check that logger_factory is in the configuration
        assert "logger_factory" in call_args[1]
        # The actual value might be a mock, so we just verify it's configured
        assert call_args[1]["logger_factory"] is not None

    @patch("legifrance_mcp.utils.pylogger.structlog")
    def test_get_python_logger_wrapper_class_configuration(self, mock_structlog):
        """Test that wrapper_class is configured correctly."""
        # Arrange
        mock_structlog.get_logger.return_value = Mock()

        # Act
        with patch("legifrance_mcp.utils.pylogger._LOGGING_CONFIGURED", False):
            get_python_logger()

        # Assert
        mock_structlog.configure.assert_called_once()
        call_args = mock_structlog.configure.call_args
        assert call_args[1]["wrapper_class"] == mock_structlog.stdlib.BoundLogger

    @patch("legifrance_mcp.utils.pylogger.structlog")
    def test_get_python_logger_cache_logger_configuration(self, mock_structlog):
        """Test that cache_logger_on_first_use is configured correctly."""
        # Arrange
        mock_structlog.get_logger.return_value = Mock()

        # Act
        with patch("legifrance_mcp.utils.pylogger._LOGGING_CONFIGURED", False):
            get_python_logger()

        # Assert
        mock_structlog.configure.assert_called_once()
        call_args = mock_structlog.configure.call_args
        assert call_args[1]["cache_logger_on_first_use"] is True

    def test_get_python_logger_return_type(self):
        """Test that the function returns the correct type."""
        # Act
        logger = get_python_logger()

        # Assert
        assert logger is not None
        # The logger should be a structlog logger instance

    def test_get_python_logger_function_signature(self):
        """Test that the function has the correct signature."""
        # Assert
        import inspect

        sig = inspect.signature(get_python_logger)
        assert "log_level" in sig.parameters
        assert sig.parameters["log_level"].default == "INFO"
        assert "log_file" in sig.parameters
        assert sig.parameters["log_file"].default is None

    def test_get_python_logger_multiple_calls(self):
        """Test that multiple calls to get_python_logger work correctly."""
        # Act
        logger1 = get_python_logger("INFO")
        logger2 = get_python_logger("DEBUG")
        logger3 = get_python_logger()

        # Assert
        assert logger1 is not None
        assert logger2 is not None
        assert logger3 is not None
        assert hasattr(logger1, "info")
        assert hasattr(logger2, "info")
        assert hasattr(logger3, "info")

    def test_get_python_logger_logging_functionality(self):
        """Test that the logger can be used for logging."""
        # Arrange
        logger = get_python_logger()

        # Act & Assert - should not raise any exceptions
        try:
            logger.info("Test info message")
            logger.error("Test error message")
            logger.warning("Test warning message")
            logger.debug("Test debug message")
            logger.critical("Test critical message")
        except Exception as e:
            pytest.fail(f"Logger should not raise exceptions: {e}")

    def test_get_python_logger_with_structured_logging(self):
        """Test that the logger supports structured logging."""
        # Arrange
        logger = get_python_logger()

        # Act & Assert - should not raise any exceptions
        try:
            logger.info("Test message", user_id=123, action="test")
            logger.error("Test error", error_code=500, component="test")
        except Exception as e:
            pytest.fail(f"Structured logging should not raise exceptions: {e}")

    def test_get_python_logger_import(self):
        """Test that the module can be imported without errors."""
        # Act & Assert
        try:
            import legifrance_mcp.utils.pylogger

            assert legifrance_mcp.utils.pylogger.get_python_logger is not None
        except ImportError as e:
            pytest.fail(f"Module should be importable: {e}")

    # Tests for force_reconfigure_all_loggers()
    @patch("legifrance_mcp.utils.pylogger.get_python_logger")
    def test_force_reconfigure_all_loggers_default_level(self, mock_get_logger):
        """Test force_reconfigure_all_loggers with default log level."""
        # Arrange
        mock_get_logger.return_value = Mock()

        # Act
        force_reconfigure_all_loggers()

        # Assert
        mock_get_logger.assert_called_once_with("INFO", log_file=None)

    @patch("legifrance_mcp.utils.pylogger.get_python_logger")
    def test_force_reconfigure_all_loggers_custom_level(self, mock_get_logger):
        """Test force_reconfigure_all_loggers with custom log level."""
        # Arrange
        mock_get_logger.return_value = Mock()
        custom_level = "DEBUG"

        # Act
        force_reconfigure_all_loggers(custom_level)

        # Assert
        mock_get_logger.assert_called_once_with(custom_level, log_file=None)

    @patch("legifrance_mcp.utils.pylogger._LOGGING_CONFIGURED", True)
    @patch("legifrance_mcp.utils.pylogger.get_python_logger")
    def test_force_reconfigure_resets_global_flag(self, mock_get_logger):
        """Test that force_reconfigure_all_loggers resets the global configuration flag."""
        # Arrange
        mock_get_logger.return_value = Mock()

        # Verify initial state
        import legifrance_mcp.utils.pylogger as pylogger_module

        pylogger_module._LOGGING_CONFIGURED = True

        # Act
        force_reconfigure_all_loggers()

        # Assert - the function should reset the flag and then call get_python_logger
        # which will set it back to True
        mock_get_logger.assert_called_once_with("INFO", log_file=None)

    # Tests for get_uvicorn_log_config()
    def test_get_uvicorn_log_config_default_level(self):
        """Test get_uvicorn_log_config with default log level."""
        # Act
        config = get_uvicorn_log_config()

        # Assert
        assert isinstance(config, dict)
        assert "version" in config
        assert config["version"] == 1
        assert "disable_existing_loggers" in config
        assert config["disable_existing_loggers"] is False
        assert "formatters" in config
        assert "handlers" in config
        assert "loggers" in config

    def test_get_uvicorn_log_config_custom_level(self):
        """Test get_uvicorn_log_config with custom log level."""
        # Arrange
        custom_level = "DEBUG"

        # Act
        config = get_uvicorn_log_config(custom_level)

        # Assert
        assert isinstance(config, dict)
        assert config["version"] == 1
        # Check that the custom level is applied to base loggers
        base_loggers = [
            "",
            "uvicorn",
            "uvicorn.error",
            "uvicorn.asgi",
            "uvicorn.protocols",
        ]
        for logger_name in base_loggers:
            if logger_name in config["loggers"]:
                assert config["loggers"][logger_name]["level"] == custom_level

    def test_get_uvicorn_log_config_case_insensitive(self):
        """Test that get_uvicorn_log_config converts log level to uppercase."""
        # Arrange
        lower_level = "debug"

        # Act
        config = get_uvicorn_log_config(lower_level)

        # Assert
        assert isinstance(config, dict)
        # Check that level is converted to uppercase
        base_loggers = [
            "",
            "uvicorn",
            "uvicorn.error",
            "uvicorn.asgi",
            "uvicorn.protocols",
        ]
        for logger_name in base_loggers:
            if logger_name in config["loggers"]:
                assert config["loggers"][logger_name]["level"] == "DEBUG"

    def test_get_uvicorn_log_config_formatters(self):
        """Test that get_uvicorn_log_config includes proper formatters."""
        # Act
        config = get_uvicorn_log_config()

        # Assert
        assert "formatters" in config
        assert "default" in config["formatters"]
        assert "access" in config["formatters"]

        # Check formatter structure
        default_formatter = config["formatters"]["default"]
        assert "()" in default_formatter
        assert "processor" in default_formatter
        assert "foreign_pre_chain" in default_formatter

    def test_get_uvicorn_log_config_handlers(self):
        """Test that get_uvicorn_log_config includes proper handlers."""
        # Act
        config = get_uvicorn_log_config()

        # Assert
        assert "handlers" in config
        assert "default" in config["handlers"]
        assert "access" in config["handlers"]

        # Check handler structure
        default_handler = config["handlers"]["default"]
        assert "formatter" in default_handler
        assert "class" in default_handler
        assert "stream" in default_handler

    def test_get_uvicorn_log_config_streams_to_stderr(self):
        config = get_uvicorn_log_config()

        assert config["handlers"]["default"]["stream"] == "ext://sys.stderr"
        assert config["handlers"]["access"]["stream"] == "ext://sys.stderr"

    def test_get_uvicorn_log_config_with_log_file_adds_file_handler(self, tmp_path):
        log_file = tmp_path / "uvicorn.log"
        config = get_uvicorn_log_config(log_file=log_file)

        assert "file" in config["handlers"]
        assert config["handlers"]["file"]["filename"] == str(log_file)
        assert "file" in config["loggers"][""]["handlers"]

    def test_get_uvicorn_log_config_without_log_file_has_no_file_handler(self):
        config = get_uvicorn_log_config()

        assert "file" not in config["handlers"]

    # Tests for logger constants and sets
    def test_logger_constants_are_sets(self):
        """Test that all logger constants are sets."""
        assert isinstance(HTTP_CLIENT_LOGGERS, set)
        assert isinstance(MCP_LOGGERS, set)
        assert isinstance(THIRD_PARTY_LOGGERS, set)

    def test_logger_constants_not_empty(self):
        """Test that all logger constants contain entries."""
        assert len(HTTP_CLIENT_LOGGERS) > 0
        assert len(MCP_LOGGERS) > 0
        assert len(THIRD_PARTY_LOGGERS) > 0

    def test_third_party_loggers_aggregation(self):
        """Test that THIRD_PARTY_LOGGERS is the union of all logger sets."""
        expected = HTTP_CLIENT_LOGGERS | MCP_LOGGERS
        assert THIRD_PARTY_LOGGERS == expected

    def test_logger_constants_contain_expected_entries(self):
        """Test that logger constants contain expected specific entries."""
        # HTTP clients
        assert "urllib3" in HTTP_CLIENT_LOGGERS
        assert "requests" in HTTP_CLIENT_LOGGERS
        assert "httpx" in HTTP_CLIENT_LOGGERS

        # MCP
        assert "fastmcp" in MCP_LOGGERS

    # Tests for internal helper functions
    def test_clear_handlers(self):
        """Test _clear_handlers function."""
        # Arrange
        mock_logger = Mock()
        # Create mock lists that support clear()
        mock_handlers = Mock()
        mock_filters = Mock()
        mock_logger.handlers = mock_handlers
        mock_logger.filters = mock_filters

        # Act
        _clear_handlers(mock_logger)

        # Assert
        mock_handlers.clear.assert_called_once()
        mock_filters.clear.assert_called_once()

    @patch("legifrance_mcp.utils.pylogger.logging")
    @patch("legifrance_mcp.utils.pylogger._clear_handlers")
    def test_setup_logger_regular_logger(self, mock_clear_handlers, mock_logging):
        """Test _setup_logger applies the configured level and propagates."""
        # Arrange
        logger_name = "test_logger"
        log_level = "INFO"
        mock_logger = Mock()
        mock_logging.getLogger.return_value = mock_logger

        # Act
        _setup_logger(logger_name, log_level)

        # Assert
        mock_logging.getLogger.assert_called_once_with(logger_name)
        mock_clear_handlers.assert_called_once_with(mock_logger)
        mock_logger.setLevel.assert_called_once_with(log_level)
        assert mock_logger.propagate is True

    @patch("legifrance_mcp.utils.pylogger._setup_logger")
    def test_configure_third_party_loggers(self, mock_setup_logger):
        """Test _configure_third_party_loggers function.

        Does NOT clear the root logger's handlers -- that's
        _configure_root_handlers's job now, called once per
        (re)configuration rather than on every call (previously this
        function cleared root's handlers unconditionally on every call,
        which would silently wipe out the stderr/file handlers
        _configure_root_handlers sets up the moment anything called
        get_python_logger() a second time). See issue #16.
        """
        # Arrange
        log_level = "DEBUG"

        # Act
        _configure_third_party_loggers(log_level)

        # Assert
        # Check that _setup_logger is called for each third-party logger
        expected_calls = len(THIRD_PARTY_LOGGERS)
        assert mock_setup_logger.call_count == expected_calls

        # Verify all third-party loggers were configured
        configured_loggers = {call[0][0] for call in mock_setup_logger.call_args_list}
        assert configured_loggers == THIRD_PARTY_LOGGERS

    # Tests for global state management
    @patch("legifrance_mcp.utils.pylogger.structlog")
    def test_logging_configured_flag_prevents_reconfiguration(self, mock_structlog):
        """Test that _LOGGING_CONFIGURED flag prevents reconfiguration."""
        # Arrange
        mock_structlog.get_logger.return_value = Mock()
        import legifrance_mcp.utils.pylogger as pylogger_module

        # First call should configure
        pylogger_module._LOGGING_CONFIGURED = False
        get_python_logger()
        first_call_count = mock_structlog.configure.call_count

        # Second call should not configure again
        get_python_logger()
        second_call_count = mock_structlog.configure.call_count

        # Assert
        assert first_call_count == 1
        assert second_call_count == 1  # Should still be 1, not 2

    def test_global_state_management_with_force_reconfigure(self):
        """Test that force_reconfigure properly manages global state."""
        # Arrange
        import legifrance_mcp.utils.pylogger as pylogger_module

        # Set initial state
        pylogger_module._LOGGING_CONFIGURED = True

        # Act
        force_reconfigure_all_loggers()

        # Assert - the flag should be True after force_reconfigure (since it calls get_python_logger)
        assert pylogger_module._LOGGING_CONFIGURED is True
