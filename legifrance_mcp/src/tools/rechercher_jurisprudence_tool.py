"""Judicial case-law search tool for the Legifrance MCP Server.

Searches the JURI database (Cour de cassation and other judicial courts)
via pylegifrance.fonds.juri.JuriAPI. The search plumbing is shared with
the administrative (CETAT) tool via legifrance_client.search_juri.
"""

from typing import Any, Dict, List, Optional

from starlette.concurrency import run_in_threadpool

from legifrance_mcp.src.legifrance_client import search_juri
from legifrance_mcp.utils.pylogger import get_python_logger

logger = get_python_logger()

# Historical tool parameter names differ from pylegifrance's own
# JuriSearchRequest field names; fond-specific extras on top of the
# shared JURI_ARG_MAP base.
_ARG_MAP = {
    "publication_bulletin": "publication_bulletin",
    "juridiction_judiciaire": "juridiction_judiciaire",
}


async def rechercher_jurisprudence_judiciaire(
    search: str,
    publication_bulletin: Optional[List[str]] = None,
    sort: Optional[str] = None,
    champ: Optional[str] = None,
    type_recherche: Optional[str] = None,
    proximite: Optional[int] = None,
    page_size: Optional[int] = None,
    page: Optional[int] = None,
    largest_page: bool = False,
    juri_keys: Optional[List[str]] = None,
    juridiction_judiciaire: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """Recherche des jurisprudences judiciaires dans la base JURI de Légifrance.

    TOOL_NAME=rechercher_jurisprudence_judiciaire
    DISPLAY_NAME=Recherche de jurisprudence judiciaire
    USECASE=Trouver des décisions de justice judiciaires (Cour de cassation, cours d'appel) par mots-clés ou numéro d'affaire. Ne couvre PAS le contentieux administratif/fiscal (Conseil d'État) : utiliser rechercher_jurisprudence_administrative pour cela
    INSTRUCTIONS=1. Fournir les termes ou numéro d'affaire, 2. Affiner avec champ/type_recherche/juridiction_judiciaire/sort si besoin
    INPUT_DESCRIPTION=search (termes ou numéro d'affaire, requis et non vide), publication_bulletin (['T'] ou ['F']), sort ("PERTINENCE"/"DATE_DESC"/"DATE_ASC"), champ, type_recherche (UN_DES_MOTS/EXACTE/TOUS_LES_MOTS_DANS_UN_CHAMP/AUCUN_DES_MOTS/AUCUNE_CORRESPONDANCE_A_CETTE_EXPRESSION), proximite (1-100), page_size (max 20), page (numéro de page, 1-based, défaut 1), largest_page (utiliser la taille de page maximale), juri_keys (champs à extraire), juridiction_judiciaire (liste de juridictions)
    OUTPUT_DESCRIPTION=Dictionnaire avec status, décisions formatées en Markdown, et message
    EXAMPLES=rechercher_jurisprudence_judiciaire("rupture brutale des relations commerciales établies", sort="DATE_DESC")
    PREREQUISITES=None
    RELATED_TOOLS=rechercher_jurisprudence_administrative (pour le Conseil d'État/contentieux administratif et fiscal), rechercher_jurisprudence_judilibre (source complémentaire), rechercher_code/rechercher_dans_texte_legal (pour retrouver les textes visés)

    I/O-bound operation - uses async def for the underlying Légifrance API call.

    Returns:
        Dict[str, Any]: status, décisions formatées en Markdown, et message.
    """
    # The whole search body (validation + blocking network I/O + rate-limit
    # sleeps) runs in a worker thread so a throttled call can't freeze the
    # event loop under the HTTP transport (issue #48).
    return await run_in_threadpool(
        search_juri,
        fond="JURI",
        operation="rechercher_jurisprudence_judiciaire",
        arguments={
            "search": search,
            "publication_bulletin": publication_bulletin,
            "sort": sort,
            "champ": champ,
            "type_recherche": type_recherche,
            "proximite": proximite,
            "juridiction_judiciaire": juridiction_judiciaire,
            "page_size": page_size,
            "page": page,
            "largest_page": largest_page,
            "juri_keys": juri_keys,
        },
        arg_map=_ARG_MAP,
        search_error_message="Fournir des termes de recherche ou un numéro d'affaire.",
        failure_message="Échec de la recherche de jurisprudence.",
    )
