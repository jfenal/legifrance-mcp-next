"""Legal text search tool for the Legifrance MCP Server.

Searches articles within legal texts (lois, ordonnances, décrets, arrêtés)
via pylegifrance.fonds.loda.Loda.
"""

from typing import Any, Dict, Optional

from pylegifrance.fonds.loda import Loda
from pylegifrance.models.loda.search import SearchRequest as LodaSearchRequest
from starlette.concurrency import run_in_threadpool

from legifrance_mcp.src.legifrance_client import (
    MAX_PAGE_SIZE,
    VALID_LODA_CHAMPS,
    clamp_page,
    clamp_page_size,
    clamp_proximity,
    empty_search_guidance,
    err,
    format_results,
    get_legifrance_client,
    is_valid_type_recherche,
    normalize_type_recherche,
    ok,
    resolve_enum_value,
    type_recherche_error,
)
from legifrance_mcp.utils.pylogger import get_python_logger

logger = get_python_logger()


async def rechercher_dans_texte_legal(
    search: Optional[str] = None,
    text_id: Optional[str] = None,
    champ: Optional[str] = None,
    type_recherche: Optional[str] = None,
    proximite: Optional[int] = None,
    page_size: Optional[int] = None,
    page: Optional[int] = None,
) -> Dict[str, Any]:
    """Recherche un article dans un texte légal (loi, ordonnance, décret, arrêté).

    TOOL_NAME=rechercher_dans_texte_legal
    DISPLAY_NAME=Recherche dans les textes légaux
    USECASE=Trouver un article précis ou des mots-clés dans une loi, ordonnance, décret ou arrêté
    INSTRUCTIONS=1. Fournir text_id (numéro de texte, ex "78-17") et/ou search (mots-clés), 2. Affiner avec champ/type_recherche/proximite si besoin
    INPUT_DESCRIPTION=text_id (numéro du texte, format AAAA-NUMERO), search (mots-clés ou numéro d'article, non vide), champ (zone de recherche, insensible à la casse et aux accents; valeurs courantes "ALL"/"TITLE"/"NUM_ARTICLE"/"ARTICLE", la liste complète est renvoyée en cas de valeur invalide), type_recherche (UN_DES_MOTS/EXACTE/TOUS_LES_MOTS_DANS_UN_CHAMP/AUCUN_DES_MOTS/AUCUNE_CORRESPONDANCE_A_CETTE_EXPRESSION), proximite (distance max en mots, 1-100), page_size (nombre de résultats, max 20, défaut: la taille maximale), page (numéro de page, 1-based, défaut 1). Au moins un de search/text_id est requis.
    OUTPUT_DESCRIPTION=Dictionnaire avec status, résultats formatés en Markdown, et message
    EXAMPLES=rechercher_dans_texte_legal(text_id="78-17", search="7", champ="NUM_ARTICLE"), rechercher_dans_texte_legal(search="signature électronique validité conditions")
    PREREQUISITES=None
    RELATED_TOOLS=rechercher_code (pour les codes), get_text_history (historique des modifications d'un texte)

    I/O-bound operation - uses async def for the underlying Légifrance API call.

    Args:
        search: Mots-clés de recherche ou numéro d'article (non vide si fourni).
        text_id: Le numéro du texte (format AAAA-NUMERO, ex: "78-17").
        champ: Champ de recherche (valeurs de l'enum TypeChamp de Légifrance).
        type_recherche: Type de recherche (valeurs de l'enum TypeRecherche).
        proximite: Distance maximale en mots entre les termes recherchés (1-100).
        page_size: Nombre de résultats (max 20, défaut: la taille maximale).
        page: Numéro de page à afficher (1-based, défaut 1).

    Returns:
        Dict[str, Any]: status, résultats formatés en Markdown, et message.
    """
    try:
        if search is not None and not search.strip():
            return err(
                "rechercher_dans_texte_legal",
                "search ne peut pas être vide.",
                "Fournir des mots-clés, ou omettre search pour chercher par text_id uniquement.",
            )
        if text_id is not None and not text_id.strip():
            return err(
                "rechercher_dans_texte_legal",
                "text_id ne peut pas être vide.",
                "Fournir un numéro de texte (ex: '78-17'), ou omettre text_id pour chercher par mots-clés uniquement.",
            )
        if search is None and text_id is None:
            return err(
                "rechercher_dans_texte_legal",
                "search ou text_id est requis.",
                "Fournir au moins des mots-clés (search) ou un numéro de texte (text_id).",
            )
        # Folded matching (case/accent-insensitive), consistent with
        # code_name and type_recherche handling elsewhere (issue #49).
        resolved_champ = None
        if champ is not None:
            resolved_champ = resolve_enum_value(champ, VALID_LODA_CHAMPS)
            if resolved_champ is None:
                return err(
                    "rechercher_dans_texte_legal",
                    f"champ invalide: {champ!r}",
                    f"Valeurs valides: {', '.join(VALID_LODA_CHAMPS)}",
                )
        if type_recherche is not None and not is_valid_type_recherche(type_recherche):
            return err(
                "rechercher_dans_texte_legal",
                type_recherche_error(type_recherche),
                "Corriger type_recherche et relancer la recherche.",
            )

        effective_page = clamp_page(page)
        kwargs: Dict[str, Any] = {}
        if search is not None:
            kwargs["search"] = search.strip()
        if text_id is not None:
            kwargs["text_id"] = text_id
        if resolved_champ is not None:
            kwargs["champ"] = resolved_champ
        if type_recherche is not None:
            kwargs["type_recherche"] = normalize_type_recherche(type_recherche)
        # The Loda model defaults to page_size=10 and Loda.search() fetches
        # a single page, so >10 matches were silently truncated with no
        # hint (issue #47). Default to MAX_PAGE_SIZE, like the JURI tools.
        effective_page_size = clamp_page_size(page_size)
        if effective_page_size is None:
            effective_page_size = MAX_PAGE_SIZE
        kwargs["page_size"] = effective_page_size
        if proximite is not None:
            kwargs["proximity"] = clamp_proximity(proximite)
        if effective_page is not None and effective_page > 1:
            kwargs["page_number"] = effective_page

        query = LodaSearchRequest(**kwargs)
        # Blocking network I/O + rate-limit sleeps off the event loop so a
        # throttled call can't freeze the HTTP transport (issue #48).
        results = await run_in_threadpool(Loda(get_legifrance_client()).search, query)

        if not results:
            # Issue #86: actionable guidance instead of a bare dead end.
            # Term-based hints only apply when a search was given (a
            # text_id-only lookup has no terms to broaden).
            retry: list[str] = []
            if search is not None:
                retry.append(
                    "Élargir les termes : moins de mots-clés ou termes plus généraux."
                )
                # An explicit champ/type_recherche/proximity makes pylegifrance
                # emit a single targeted field; the broader best-effort search
                # (ALL + TEXTE + TITLE combined) only kicks in when all three
                # are omitted -- so the hint is to remove the restriction, not
                # to switch to champ="ALL" (which is still a single field).
                if resolved_champ is not None:
                    retry.append(
                        "Retirer le paramètre champ : sans restriction, la "
                        "recherche combine les champs ALL, TEXTE et TITRE."
                    )
                if type_recherche is not None:
                    retry.append(
                        "Retirer type_recherche pour une recherche "
                        "best-effort sur tous les types."
                    )
                if proximite is not None:
                    retry.append("Retirer ou augmenter proximite.")
            return ok(
                "rechercher_dans_texte_legal",
                "Aucun résultat.",
                empty_search_guidance(
                    "Aucun texte trouvé pour cette recherche.",
                    search=(None if resolved_champ == "NUM_ARTICLE" else search),
                    retry=retry,
                    redirects=[
                        "rechercher_code (recherche par article dans un code précis)",
                        "rechercher_jurisprudence_judiciaire ou "
                        "rechercher_jurisprudence_administrative (jurisprudence)",
                    ],
                ),
            )

        return ok(
            "rechercher_dans_texte_legal",
            format_results(
                results,
                lambda t: t.to_markdown(),
                page=effective_page or 1,
                page_size=effective_page_size,
            ),
            f"{len(results)} résultat(s) trouvé(s).",
        )

    except Exception as e:
        logger.error(f"Error in rechercher_dans_texte_legal tool: {e}")
        return err(
            "rechercher_dans_texte_legal",
            str(e),
            "Échec de la recherche dans le texte légal.",
        )
