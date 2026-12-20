"""Administrative case-law search tool for the Legifrance MCP Server.

Searches the CETAT database (Conseil d'État, cours administratives
d'appel, tribunaux administratifs) via pylegifrance.fonds.juri.JuriAPI.
The search plumbing is shared with the judicial (JURI) tool via
legifrance_client.search_juri.

Added in response to real-world feedback (issue #18): the judicial
rechercher_jurisprudence_judiciaire tool only searches the JURI fond
(Cour de cassation and other judicial courts) and returns irrelevant
results for administrative/tax-law questions, which belong to the
distinct CETAT corpus.
"""

from typing import Any, Dict, List, Optional

from starlette.concurrency import run_in_threadpool

from legifrance_mcp.src.legifrance_client import search_juri
from legifrance_mcp.utils.pylogger import get_python_logger

logger = get_python_logger()


async def rechercher_jurisprudence_administrative(
    search: str,
    sort: Optional[str] = None,
    champ: Optional[str] = None,
    type_recherche: Optional[str] = None,
    proximite: Optional[int] = None,
    page_size: Optional[int] = None,
    page: Optional[int] = None,
    largest_page: bool = False,
    juri_keys: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """Recherche des jurisprudences administratives dans la base CETAT de Légifrance.

    TOOL_NAME=rechercher_jurisprudence_administrative
    DISPLAY_NAME=Recherche de jurisprudence administrative
    USECASE=Trouver des décisions administratives (Conseil d'État, cours administratives d'appel, tribunaux administratifs) par mots-clés, notamment pour le contentieux fiscal et administratif
    INSTRUCTIONS=1. Fournir les termes de recherche, 2. Affiner avec champ/type_recherche/sort si besoin. Ne pas utiliser pour des questions de droit judiciaire (voir rechercher_jurisprudence_judiciaire)
    INPUT_DESCRIPTION=search (termes de recherche, requis et non vide), sort ("PERTINENCE"/"DATE_DESC"/"DATE_ASC"), champ, type_recherche (UN_DES_MOTS/EXACTE/TOUS_LES_MOTS_DANS_UN_CHAMP/AUCUN_DES_MOTS/AUCUNE_CORRESPONDANCE_A_CETTE_EXPRESSION), proximite (1-100), page_size (max 20), page (numéro de page, 1-based, défaut 1), largest_page (utiliser la taille de page maximale), juri_keys (champs à extraire)
    OUTPUT_DESCRIPTION=Dictionnaire avec status, décisions formatées en Markdown, et message
    EXAMPLES=rechercher_jurisprudence_administrative("territorialité de l'impôt sur les sociétés", sort="DATE_DESC")
    PREREQUISITES=None
    RELATED_TOOLS=rechercher_jurisprudence_judiciaire (pour le judiciaire, Cour de cassation/cours d'appel), rechercher_code/rechercher_dans_texte_legal (pour retrouver les textes visés)

    I/O-bound operation - uses async def for the underlying Légifrance API call.

    Returns:
        Dict[str, Any]: status, décisions formatées en Markdown, et message.
    """
    # The whole search body (validation + blocking network I/O + rate-limit
    # sleeps) runs in a worker thread so a throttled call can't freeze the
    # event loop under the HTTP transport (issue #48).
    return await run_in_threadpool(
        search_juri,
        fond="CETAT",
        operation="rechercher_jurisprudence_administrative",
        arguments={
            "search": search,
            "sort": sort,
            "champ": champ,
            "type_recherche": type_recherche,
            "proximite": proximite,
            "page_size": page_size,
            "page": page,
            "largest_page": largest_page,
            "juri_keys": juri_keys,
        },
        search_error_message="Fournir des termes de recherche.",
        failure_message="Échec de la recherche de jurisprudence administrative.",
    )
