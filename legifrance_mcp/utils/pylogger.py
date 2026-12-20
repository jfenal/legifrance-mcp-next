"""Structured logger utility for the Legifrance MCP server.

Everything here logs to stderr, never stdout: under the stdio transport,
stdout is the JSON-RPC protocol channel, and any stray log line written
there corrupts it for the calling client. An optional file handler can
be added on top for persisting logs past the lifetime of the MCP
client's process. See
https://github.com/jfenal/legifrance-mcp-next/issues/16.
"""

import logging
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Union

import structlog

from legifrance_mcp.utils.redaction import RedactFilter, redact_event

# HTTP clients
HTTP_CLIENT_LOGGERS = {
    "urllib3",
    "urllib3.connectionpool",
    "urllib3.util",
    "urllib3.util.retry",
    "requests",
    "httpx",
}

# MCP framework
MCP_LOGGERS = {
    "fastmcp",
    "fastmcp.server",
    "fastmcp.server.http",
    "fastmcp.utilities",
    "fastmcp.utilities.logging",
    "fastmcp.client",
    "fastmcp.transports",
}

# --- Aggregated Sets ---

THIRD_PARTY_LOGGERS: Set[str] = HTTP_CLIENT_LOGGERS | MCP_LOGGERS

_LOGGING_CONFIGURED = False


# --- Internal helpers ---


def _clear_handlers(logger: logging.Logger) -> None:
    logger.handlers.clear()
    logger.filters.clear()


def _setup_logger(logger_name: str, level: str) -> None:
    logger = logging.getLogger(logger_name)
    _clear_handlers(logger)
    logger.setLevel(level)
    logger.propagate = True


def _configure_third_party_loggers(log_level: str) -> None:
    """Apply structured logging to selected third-party loggers."""
    for name in THIRD_PARTY_LOGGERS:
        _setup_logger(name, log_level)


def _prepare_log_file(log_file: Optional[Union[str, Path]]) -> Optional[Path]:
    """Prepare a log-file path, creating missing parent directories.

    FileHandler opens the file immediately, so a nonexistent parent dir
    would raise a bare OSError at startup. Create the parents first and
    fail with a friendly, actionable message if that isn't possible.
    """
    if not log_file:
        return None
    path = Path(log_file)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        raise ValueError(
            f"LOG_FILE_PATH is not usable: the directory {path.parent} "
            f"could not be created ({e}). Check the path and permissions."
        ) from e
    return path


def _configure_root_handlers(
    log_level: str, log_file: Optional[Union[str, Path]]
) -> None:
    """Attach root logger handlers explicitly, rather than via `logging.basicConfig`.

    `basicConfig()` is a no-op once the root logger already has a handler
    from anywhere else (e.g. a third-party import) -- which is exactly
    what silently defeated the previous `stream=sys.stdout` config here.
    Explicitly clearing and re-attaching handlers makes this deterministic
    regardless of import order.

    The root logger's own level is kept at DEBUG so a file handler can
    capture full detail even when the console handler (which does honor
    `log_level`) is quieter -- each handler filters independently.

    Both handlers carry a `RedactFilter`: the structlog processor chain only
    redacts records that go through structlog, so plain stdlib records from
    third-party loggers would otherwise reach stderr/the file verbatim (#63).
    """
    root = logging.getLogger()
    root.handlers.clear()
    root.setLevel(logging.DEBUG)

    formatter = logging.Formatter("%(message)s")
    redact_filter = RedactFilter()

    stderr_handler = logging.StreamHandler(stream=sys.stderr)
    stderr_handler.setLevel(log_level)
    stderr_handler.setFormatter(formatter)
    stderr_handler.addFilter(redact_filter)
    root.addHandler(stderr_handler)

    log_path = _prepare_log_file(log_file)
    if log_path:
        file_handler = logging.FileHandler(log_path)
        file_handler.setLevel(logging.DEBUG)
        file_handler.setFormatter(formatter)
        file_handler.addFilter(redact_filter)
        root.addHandler(file_handler)


# --- Public API ---


def force_reconfigure_all_loggers(
    log_level: str = "INFO", *, log_file: Optional[Union[str, Path]] = None
) -> None:
    """Force logger reconfiguration, even if already initialized."""
    global _LOGGING_CONFIGURED
    _LOGGING_CONFIGURED = False
    get_python_logger(log_level, log_file=log_file)


def setup_logging(
    log_level: str = "INFO", *, log_file: Optional[Union[str, Path]] = None
) -> structlog.BoundLogger:
    """Configure logging once, explicitly -- the single setup point.

    The server entry point (src/main.py) calls this before anything else
    logs, so PYTHON_LOG_LEVEL/LOG_FILE_PATH from settings always take
    effect. Unlike `get_python_logger`'s auto-configuration fallback,
    this always reconfigures: any import-time default configuration is
    superseded, not latched in.

    `log_file`: when given, also writes full-detail (DEBUG+) logs to
    this path (missing parent dirs are created), independent of
    `log_level` (which only governs the stderr/console handler).
    """
    global _LOGGING_CONFIGURED
    log_level = log_level.upper()

    _configure_root_handlers(log_level, log_file)

    structlog.configure(
        processors=[
            structlog.stdlib.filter_by_level,
            structlog.stdlib.add_logger_name,
            structlog.stdlib.add_log_level,
            structlog.stdlib.PositionalArgumentsFormatter(),
            structlog.processors.TimeStamper(fmt="iso"),
            structlog.processors.StackInfoRenderer(),
            structlog.processors.format_exc_info,
            redact_event,
            structlog.processors.UnicodeDecoder(),
            structlog.processors.JSONRenderer(),
        ],
        context_class=dict,
        logger_factory=structlog.stdlib.LoggerFactory(),
        wrapper_class=structlog.stdlib.BoundLogger,
        cache_logger_on_first_use=True,
    )

    _configure_third_party_loggers(log_level)
    _LOGGING_CONFIGURED = True
    return structlog.get_logger()


def get_python_logger(
    log_level: str = "INFO", *, log_file: Optional[Union[str, Path]] = None
) -> structlog.BoundLogger:
    """Get a configured structlog logger.

    If logging has not been explicitly configured yet (library imports,
    direct app boot), this falls back to configuring with these defaults.
    The server entry point calls `setup_logging()` first, which always
    wins over this fallback.

    `log_file`: when given, also writes full-detail (DEBUG+) logs to
    this path, independent of `log_level` (which only governs the
    stderr/console handler). Opt-in, since writing a file is a side
    effect not every caller wants.
    """
    global _LOGGING_CONFIGURED
    log_level = log_level.upper()

    if not _LOGGING_CONFIGURED:
        return setup_logging(log_level, log_file=log_file)

    _configure_third_party_loggers(log_level)
    return structlog.get_logger()


def get_uvicorn_log_config(
    log_level: str = "INFO", *, log_file: Optional[Union[str, Path]] = None
) -> Dict[str, Any]:
    """Return a Uvicorn-compatible logging config that integrates with structlog.

    Logs to stderr (not stdout -- consistent with `get_python_logger`,
    even though stdout isn't protocol-sensitive for the HTTP transport
    the way it is for stdio). `log_file`: optionally also write full-
    detail (DEBUG+) logs to this path.
    """
    log_level = log_level.upper()
    log_path = _prepare_log_file(log_file)
    default_formatter = {
        "()": "structlog.stdlib.ProcessorFormatter",
        "processor": structlog.processors.JSONRenderer(),
        "foreign_pre_chain": [
            structlog.stdlib.add_log_level,
            structlog.processors.TimeStamper(fmt="iso"),
            structlog.processors.StackInfoRenderer(),
            structlog.processors.format_exc_info,
            redact_event,
            structlog.processors.UnicodeDecoder(),
        ],
    }

    handler_names = ["default"] + (["file"] if log_path else [])
    access_handler_names = ["access"] + (["file"] if log_path else [])

    def make_logger_config(
        names: List[str], level: str, handlers: Optional[List[str]] = None
    ) -> Dict[str, Any]:
        bound_handlers = handlers if handlers is not None else handler_names
        return {
            name: {
                "handlers": bound_handlers,
                "level": level,
                "propagate": False,
            }
            for name in names
        }

    # Base uvicorn loggers
    base_loggers = ["", "uvicorn", "uvicorn.error", "uvicorn.asgi", "uvicorn.protocols"]
    access_loggers = ["uvicorn.access"]

    handlers: Dict[str, Any] = {
        "default": {
            "formatter": "default",
            "class": "logging.StreamHandler",
            "stream": "ext://sys.stderr",
        },
        "access": {
            "formatter": "access",
            "class": "logging.StreamHandler",
            "stream": "ext://sys.stderr",
        },
    }
    if log_path:
        handlers["file"] = {
            "formatter": "default",
            "class": "logging.FileHandler",
            "filename": str(log_path),
            "level": "DEBUG",
        }

    return {
        "version": 1,
        "disable_existing_loggers": False,
        "formatters": {
            "default": default_formatter,
            "access": default_formatter,
        },
        "handlers": handlers,
        "loggers": {
            **make_logger_config(base_loggers, log_level),
            **make_logger_config(
                access_loggers, log_level, handlers=access_handler_names
            ),
            **make_logger_config(list(THIRD_PARTY_LOGGERS), log_level),
        },
    }
