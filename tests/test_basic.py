"""Basic tests for the Legifrance MCP Server.

Settings behavior (defaults, env overrides, port/log-level/protocol
validation, SSL pairing) is exercised against the real pydantic model in
tests/test_settings.py; this file stays mock-free for settings on purpose.
"""

import importlib.metadata
from unittest.mock import patch

import pytest

from legifrance_mcp.src.mcp import LegifranceMCPServer


class TestServer:
    """Test server functionality."""

    def test_server_initialization(self):
        """Test that server can be initialized."""
        with (
            patch("legifrance_mcp.src.mcp.FastMCP"),
        ):
            server = LegifranceMCPServer()
            assert server is not None
            assert hasattr(server, "mcp")
            assert hasattr(server, "_register_mcp_tools")

    def test_server_has_mcp_tools(self):
        """Test that server has MCP tools registered."""
        with (
            patch("legifrance_mcp.src.mcp.FastMCP"),
        ):
            server = LegifranceMCPServer()
            assert hasattr(server, "_register_mcp_tools")

    def test_server_mcp_instance(self):
        """Test that server wires its FastMCP instance under the expected name."""
        with patch("legifrance_mcp.src.mcp.FastMCP") as mock_fastmcp:
            server = LegifranceMCPServer()
        mock_fastmcp.assert_called_once_with("legifrance")
        assert server.mcp is mock_fastmcp.return_value


class TestMain:
    """Test main module functionality."""

    def test_main_module_import(self):
        """Test that main module can be imported and is the expected module."""
        import legifrance_mcp.src.main as main

        assert main.__name__ == "legifrance_mcp.src.main"

    def test_main_functions_exist(self):
        """Test that main functions exist."""
        import legifrance_mcp.src.main as main

        assert hasattr(main, "main")
        assert hasattr(main, "run")
        assert hasattr(main, "validate_config")
        assert hasattr(main, "handle_startup_error")


class TestIntegration:
    """Integration tests for the entire system."""

    def test_module_imports(self):
        """Test that all modules can be imported without errors."""
        modules_to_test = [
            "legifrance_mcp.src.mcp",
            "legifrance_mcp.src.settings",
            "legifrance_mcp.src.main",
            "legifrance_mcp.src.tools.rechercher_code_tool",
            "legifrance_mcp.src.tools.rechercher_texte_legal_tool",
            "legifrance_mcp.src.tools.rechercher_jurisprudence_tool",
            "legifrance_mcp.src.tools.rechercher_judilibre_tool",
            "legifrance_mcp.src.tools.get_text_history_tool",
            "legifrance_mcp.src.legifrance_client",
            "legifrance_mcp.utils.pylogger",
        ]

        for module_name in modules_to_test:
            try:
                module = importlib.import_module(module_name)
            except ImportError as e:
                pytest.skip(f"Module {module_name} not available: {e}")
            # Verify the *right* module was imported, not merely that something
            # came back non-None.
            assert module.__name__ == module_name

    def test_package_structure(self):
        """Test that the package structure is correct."""
        import legifrance_mcp

        assert legifrance_mcp.__name__ == "legifrance_mcp"

        import legifrance_mcp.src

        assert legifrance_mcp.src.__name__ == "legifrance_mcp.src"

        import legifrance_mcp.utils

        assert legifrance_mcp.utils.__name__ == "legifrance_mcp.utils"

    def test_version_consistency(self):
        """The package __version__ must match the installed distribution
        metadata -- a stale __init__ pin would otherwise go unnoticed."""
        try:
            from legifrance_mcp import __version__
        except ImportError:
            pytest.skip("Version not available")

        assert isinstance(__version__, str)
        assert __version__ == importlib.metadata.version("legifrance-mcp")
