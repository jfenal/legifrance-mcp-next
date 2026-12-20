"""Pytest configuration and common fixtures."""

from unittest.mock import Mock

import pytest


@pytest.fixture(autouse=True)
def isolate_ambient_credentials(monkeypatch):
    """Keep a developer's ambient ``.env`` credentials out of the test session.

    ``Settings`` is a module-level singleton built at import time, so
    ``monkeypatch.setenv()`` alone cannot reach it: code that did
    ``from legifrance_mcp.src.settings import settings`` holds a reference to
    the same object. Patching the attributes on that shared object is what
    actually neutralizes the keys for every consumer at test time. The
    Légifrance/Judilibre vars are also dropped from ``os.environ`` so a
    re-instantiated ``Settings()`` (or a spawned subprocess) cannot pick them
    back up. ``monkeypatch`` restores everything after each test.

    Tests that need credentials must set them explicitly (see the
    ``piste_credentials`` fixture in ``test_tools.py``), which runs after this
    one and overrides the neutralized values.
    """
    from legifrance_mcp.src import settings as settings_module

    monkeypatch.setattr(
        settings_module.settings, "LEGIFRANCE_OAUTH_ID", "", raising=False
    )
    # LEGIFRANCE_OAUTH_SECRET and JUDILIBRE_API_KEY are Optional[SecretStr];
    # neutralize them with None (not "") so the value still matches the field's
    # type contract. Consumers treat both None and an empty secret as "missing".
    monkeypatch.setattr(
        settings_module.settings, "LEGIFRANCE_OAUTH_SECRET", None, raising=False
    )
    monkeypatch.setattr(
        settings_module.settings, "JUDILIBRE_API_KEY", None, raising=False
    )
    for var in ("LEGIFRANCE_OAUTH_ID", "LEGIFRANCE_OAUTH_SECRET", "JUDILIBRE_API_KEY"):
        monkeypatch.delenv(var, raising=False)


@pytest.fixture
def mock_settings():
    """Provide mock settings for testing."""
    settings = Mock()
    settings.MCP_HOST = "0.0.0.0"
    settings.MCP_PORT = 4000
    settings.MCP_TRANSPORT_PROTOCOL = "streamable-http"
    settings.PYTHON_LOG_LEVEL = "INFO"
    settings.MCP_SSL_KEYFILE = None
    settings.MCP_SSL_CERTFILE = None
    return settings


@pytest.fixture
def mock_logger():
    """Provide mock logger for testing."""
    logger = Mock()
    logger.info = Mock()
    logger.error = Mock()
    logger.warning = Mock()
    logger.debug = Mock()
    logger.critical = Mock()
    return logger


@pytest.fixture
def mock_fastmcp():
    """Provide mock FastMCP for testing."""
    mcp = Mock()
    mcp.tool = Mock()
    mcp.resource = Mock()
    mcp.prompt = Mock()
    mcp.http_app = Mock()
    return mcp


@pytest.fixture
def sample_code():
    """Provide sample code for testing."""
    return """def add(a, b):
    return a + b

def multiply(x, y):
    return x * y"""


@pytest.fixture
def sample_error_response():
    """Provide sample error response for testing."""
    return {
        "status": "error",
        "error": "Test error message",
        "message": "Failed to perform operation",
    }


@pytest.fixture
def sample_success_response():
    """Provide sample success response for testing."""
    return {
        "status": "success",
        "operation": "test_operation",
        "result": 42,
        "message": "Operation completed successfully",
    }


@pytest.fixture
def mock_context():
    """Provide mock MCP context for testing."""
    context = Mock()
    context.info = Mock()
    context.error = Mock()
    context.warning = Mock()
    return context


@pytest.fixture
def mock_path():
    """Provide mock path for file operations."""
    mock_path_instance = Mock()
    mock_path_instance.parent = Mock()
    mock_path_instance.parent.__truediv__ = Mock(return_value=Mock())
    return mock_path_instance


@pytest.fixture
def mock_structlog():
    """Provide mock structlog for testing."""
    mock_structlog = Mock()
    mock_structlog.configure = Mock()
    mock_structlog.get_logger = Mock(return_value=Mock())
    mock_structlog.stdlib = Mock()
    mock_structlog.stdlib.LoggerFactory = Mock()
    mock_structlog.stdlib.BoundLogger = Mock()
    mock_structlog.stdlib.filter_by_level = Mock()
    mock_structlog.stdlib.add_logger_name = Mock()
    mock_structlog.stdlib.add_log_level = Mock()
    mock_structlog.stdlib.PositionalArgumentsFormatter = Mock()
    mock_structlog.processors = Mock()
    mock_structlog.processors.TimeStamper = Mock()
    mock_structlog.processors.StackInfoRenderer = Mock()
    mock_structlog.processors.format_exc_info = Mock()
    mock_structlog.processors.UnicodeDecoder = Mock()
    mock_structlog.processors.JSONRenderer = Mock()
    return mock_structlog


@pytest.fixture
def mock_app():
    """Provide mock FastAPI app for testing."""
    app = Mock()
    app.routes = [
        Mock(path="/health"),
        Mock(path="/mcp"),
        Mock(path="/mcp/tools"),
        Mock(path="/mcp/resources"),
    ]
    app.router = Mock()
    return app


@pytest.fixture
def mock_client():
    """Provide mock HTTP client for testing."""
    client = Mock()
    client.get = Mock()
    client.post = Mock()
    client.put = Mock()
    client.delete = Mock()
    return client
