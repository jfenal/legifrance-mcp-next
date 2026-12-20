"""Tests for the MCP server module."""

from unittest.mock import Mock, patch

import pytest
from pydantic import SecretStr

from legifrance_mcp.src.mcp import LegifranceMCPServer
from legifrance_mcp.src.tools.get_text_history_tool import get_text_history
from legifrance_mcp.src.tools.rechercher_code_tool import rechercher_code
from legifrance_mcp.src.tools.rechercher_judilibre_tool import (
    rechercher_jurisprudence_judilibre,
)
from legifrance_mcp.src.tools.rechercher_jurisprudence_administrative_tool import (
    rechercher_jurisprudence_administrative,
)
from legifrance_mcp.src.tools.rechercher_jurisprudence_tool import (
    rechercher_jurisprudence_judiciaire,
)
from legifrance_mcp.src.tools.rechercher_texte_legal_tool import (
    rechercher_dans_texte_legal,
)


class TestLegifranceMCPServer:
    """Test the LegifranceMCPServer class."""

    @patch("legifrance_mcp.src.mcp.force_reconfigure_all_loggers")
    @patch("legifrance_mcp.src.mcp.settings")
    @patch("legifrance_mcp.src.mcp.FastMCP")
    @patch("legifrance_mcp.src.mcp.logger")
    def test_init_success(
        self, mock_logger, mock_fastmcp, mock_settings, mock_force_reconfigure
    ):
        """Test successful initialization of LegifranceMCPServer."""
        # Arrange
        mock_mcp = Mock()
        mock_fastmcp.return_value = mock_mcp
        mock_settings.PYTHON_LOG_LEVEL = "INFO"

        # Act
        server = LegifranceMCPServer()

        # Assert
        assert server.mcp == mock_mcp
        mock_logger.info.assert_called_with(
            "Legifrance MCP Server initialized successfully"
        )
        # In tools-first architecture, we only register tools
        mock_mcp.tool.assert_called()

    @patch("legifrance_mcp.src.mcp.force_reconfigure_all_loggers")
    @patch("legifrance_mcp.src.mcp.settings")
    @patch("legifrance_mcp.src.mcp.FastMCP")
    @patch("legifrance_mcp.src.mcp.logger")
    def test_init_failure(
        self, mock_logger, mock_fastmcp, mock_settings, mock_force_reconfigure
    ):
        """Test initialization failure handling."""
        # Arrange
        mock_fastmcp.side_effect = Exception("Test error")
        mock_settings.PYTHON_LOG_LEVEL = "INFO"

        # Act & Assert
        with pytest.raises(Exception, match="Test error"):
            LegifranceMCPServer()

        mock_logger.error.assert_called_with(
            "Failed to initialize Legifrance MCP Server: Test error"
        )

    @patch("legifrance_mcp.src.mcp.force_reconfigure_all_loggers")
    @patch("legifrance_mcp.src.mcp.settings")
    @patch("legifrance_mcp.src.mcp.FastMCP")
    def test_register_mcp_tools(
        self, mock_fastmcp, mock_settings, mock_force_reconfigure
    ):
        """Test MCP tools registration."""
        # Arrange
        mock_mcp = Mock()
        mock_fastmcp.return_value = mock_mcp
        mock_settings.PYTHON_LOG_LEVEL = "INFO"
        server = LegifranceMCPServer()

        # Act
        server._register_mcp_tools()

        # Assert
        mock_mcp.tool.assert_called()

    @patch("legifrance_mcp.src.mcp.force_reconfigure_all_loggers")
    @patch("legifrance_mcp.src.mcp.settings")
    @patch("legifrance_mcp.src.mcp.FastMCP")
    def test_register_mcp_tools_functionality(
        self, mock_fastmcp, mock_settings, mock_force_reconfigure
    ):
        """Test that MCP tools registration includes all expected tools."""
        # Arrange
        mock_mcp = Mock()
        mock_fastmcp.return_value = mock_mcp
        mock_settings.PYTHON_LOG_LEVEL = "INFO"
        server = LegifranceMCPServer()

        # Act
        server._register_mcp_tools()

        # Assert
        # Tools register as `self.mcp.tool()(fn)`: the decorator mock is
        # called once per tool (twice here -- __init__ already registered
        # them). Pin the exact registered-name set, not a loose count: the
        # README documents 8 tools, and a count check silently passes when
        # one tool is dropped and another duplicated.
        decorator = mock_mcp.tool.return_value
        registered_names = {call.args[0].__name__ for call in decorator.call_args_list}
        assert registered_names == {
            "rechercher_code",
            "get_article",
            "rechercher_dans_texte_legal",
            "rechercher_jurisprudence_judiciaire",
            "rechercher_jurisprudence_administrative",
            "rechercher_jurisprudence_judilibre",
            "get_text_history",
            "legifrance_feedback",
        }

    def test_server_attributes(self):
        """Test that server has required attributes for tools-first architecture."""
        # Arrange & Act
        with (
            patch("legifrance_mcp.src.mcp.settings") as mock_settings,
            patch("legifrance_mcp.src.mcp.FastMCP"),
            patch("legifrance_mcp.src.mcp.force_reconfigure_all_loggers"),
        ):
            mock_settings.PYTHON_LOG_LEVEL = "INFO"
            server = LegifranceMCPServer()

        # Assert
        assert hasattr(server, "mcp")
        assert hasattr(server, "_register_mcp_tools")

    @patch("legifrance_mcp.src.mcp.force_reconfigure_all_loggers")
    @patch("legifrance_mcp.src.mcp.settings")
    @patch("legifrance_mcp.src.mcp.FastMCP")
    def test_tools_registered_unwrapped_rate_limiting_lives_at_client_boundary(
        self, mock_fastmcp, mock_settings, mock_force_reconfigure
    ):
        """Tools are registered as bare functions: PISTE quota enforcement
        moved to the HTTP-client boundary (legifrance_client.py wraps
        call_api/get with the shared limiter) so every Légifrance-backed
        tool shares one 2 req/s window and multi-request tool calls are
        counted per API request."""
        mock_mcp = Mock()
        mock_fastmcp.return_value = mock_mcp
        mock_settings.PYTHON_LOG_LEVEL = "INFO"

        LegifranceMCPServer()

        registered_fns = [c.args[0] for c in mock_mcp.tool.return_value.call_args_list]
        for original in [
            rechercher_code,
            rechercher_dans_texte_legal,
            rechercher_jurisprudence_judiciaire,
            rechercher_jurisprudence_administrative,
            get_text_history,
            rechercher_jurisprudence_judilibre,
        ]:
            assert original in registered_fns, (
                f"{original.__name__} should be registered unwrapped"
            )
            # No functools.wraps wrapper may shadow the bare tool.
            assert not any(
                getattr(fn, "__wrapped__", None) is original for fn in registered_fns
            )

    def test_legifrance_clients_are_wrapped_with_shared_limiters(self, monkeypatch):
        """The shared per-family limiter must be attached to the cached
        clients' HTTP methods at construction time."""
        from legifrance_mcp.src import legifrance_client as lc
        from legifrance_mcp.src.rate_limit import (
            judilibre_limiter,
            legifrance_limiter,
        )

        monkeypatch.setattr(lc, "_legifrance_client", None)
        monkeypatch.setattr(lc, "_judilibre_client", None)
        monkeypatch.setattr(lc.settings, "LEGIFRANCE_OAUTH_ID", "id")
        monkeypatch.setattr(lc.settings, "LEGIFRANCE_OAUTH_SECRET", SecretStr("secret"))
        monkeypatch.setattr(lc.settings, "JUDILIBRE_API_KEY", "key-id")

        acquired: list = []
        monkeypatch.setattr(
            legifrance_limiter, "acquire", lambda: acquired.append("legifrance")
        )
        monkeypatch.setattr(
            judilibre_limiter, "acquire", lambda: acquired.append("judilibre")
        )

        with (
            patch.object(lc, "LegifranceClient") as mock_legifrance_cls,
            patch.object(lc, "JudilibreClient") as mock_judilibre_cls,
        ):
            mock_legifrance_cls.return_value.call_api = lambda route, data: route
            mock_judilibre_cls.return_value.get = lambda route, params=None: route

            legifrance = lc.get_legifrance_client()
            judilibre = lc.get_judilibre_client()

            # The instance attribute (wrapper) shadows the raw method and
            # draws from the shared window when invoked.
            legifrance.call_api("search", {})
            judilibre.get("search")

        assert acquired == ["legifrance", "judilibre"]

    def test_tools_first_architecture_compliance(self):
        """Test that server adheres to tools-first architecture by not having resource/prompt methods."""
        # Arrange & Act
        with (
            patch("legifrance_mcp.src.mcp.settings") as mock_settings,
            patch("legifrance_mcp.src.mcp.FastMCP"),
            patch("legifrance_mcp.src.mcp.force_reconfigure_all_loggers"),
        ):
            mock_settings.PYTHON_LOG_LEVEL = "INFO"
            server = LegifranceMCPServer()

        # Assert - These methods should NOT exist in tools-first architecture
        assert not hasattr(server, "_register_mcp_resources"), (
            "_register_mcp_resources should not exist in tools-first architecture"
        )
        assert not hasattr(server, "_register_mcp_prompts"), (
            "_register_mcp_prompts should not exist in tools-first architecture"
        )
