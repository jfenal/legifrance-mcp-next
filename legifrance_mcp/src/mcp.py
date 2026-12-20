"""Legifrance MCP Server implementation.

This module contains the main Legifrance MCP Server class that provides
tools for querying French legal databases (Légifrance, Judilibre) for MCP
clients. It uses FastMCP to register and manage MCP capabilities.
"""

from fastmcp import FastMCP

# Import tools from the tools package
from legifrance_mcp.src.tools.feedback_tool import legifrance_feedback
from legifrance_mcp.src.tools.get_article_tool import get_article
from legifrance_mcp.src.tools.get_text_history_tool import get_text_history
from legifrance_mcp.src.tools.lister_articles_tool import lister_articles
from legifrance_mcp.src.tools.rechercher_code_tool import rechercher_code
from legifrance_mcp.src.tools.rechercher_dans_plusieurs_codes_tool import (
    rechercher_dans_plusieurs_codes,
)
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
from legifrance_mcp.utils.pylogger import get_python_logger

logger = get_python_logger()


class LegifranceMCPServer:
    """Main Legifrance MCP Server implementation following tools-first architecture.

    This server provides only tools, not resources or prompts, adhering to
    the tools-first architectural pattern for MCP servers.
    """

    def __init__(self):
        """Initialize the MCP server with the Légifrance/Judilibre search tools.

        Logging is configured once by the entry point -- both main.py and
        api.py call pylogger.setup_logging() before constructing this server
        -- so the constructor must not reconfigure it. Doing so would
        reintroduce the second setup point that #33 removed.
        """
        try:
            # Initialize FastMCP server
            self.mcp = FastMCP("legifrance")

            self._register_mcp_tools()

            logger.info("Legifrance MCP Server initialized successfully")

        except Exception as e:
            logger.error(f"Failed to initialize Legifrance MCP Server: {e}")
            raise

    def _register_mcp_tools(self) -> None:
        """Register MCP tools for Légifrance/Judilibre operations (tools-first architecture).

        Registers all available tools with the FastMCP server instance.
        In tools-first architecture, the server only provides tools.
        Currently includes:
        - rechercher_code: Recherche dans les codes juridiques
        - get_article: Récupération directe de la version en vigueur d'un article
        - lister_articles: Énumération des articles d'un code (table des matières)
        - rechercher_dans_plusieurs_codes: Recherche multi-codes (découvrir dans quel code se trouve une notion)
        - rechercher_dans_texte_legal: Recherche dans les textes légaux
        - rechercher_jurisprudence_judiciaire: Recherche de jurisprudence judiciaire (JURI)
        - rechercher_jurisprudence_administrative: Recherche de jurisprudence administrative (CETAT)
        - rechercher_jurisprudence_judilibre: Recherche de jurisprudence (Judilibre)
        - get_text_history: Historique des modifications d'un texte légal
        - legifrance_feedback: Retour d'utilisation (friction mécanique des outils)
        """
        # Rate limiting is NOT applied here: it lives at the HTTP-client
        # boundary (legifrance_client.py wraps call_api/get with the shared
        # per-API-family limiter from rate_limit.py) so that (a) all
        # Légifrance-backed tools share one 2 req/s window instead of each
        # getting their own, and (b) multi-request tool calls consume one
        # slot per actual API request. Decorating the tools instead would
        # count one tool invocation as one request and give each tool a
        # separate window -- up to 10 req/s aggregate against PISTE's 2.
        self.mcp.tool()(rechercher_code)
        self.mcp.tool()(get_article)
        self.mcp.tool()(lister_articles)
        self.mcp.tool()(rechercher_dans_plusieurs_codes)
        self.mcp.tool()(rechercher_dans_texte_legal)
        self.mcp.tool()(rechercher_jurisprudence_judiciaire)
        self.mcp.tool()(rechercher_jurisprudence_administrative)
        self.mcp.tool()(rechercher_jurisprudence_judilibre)
        self.mcp.tool()(get_text_history)
        # Writes to a local log file only, no PISTE call.
        self.mcp.tool()(legifrance_feedback)
