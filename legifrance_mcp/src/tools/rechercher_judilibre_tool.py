"""Judilibre case-law search tool for the Legifrance MCP Server.

Searches decisions via the Judilibre API (Cour de cassation and lower
courts), complementing rechercher_jurisprudence_judiciaire.
"""

import re
from datetime import datetime
from typing import Any, Dict, List, Optional

from pylegifrance.fonds.judilibre import JudilibreAPI
from starlette.concurrency import run_in_threadpool

from legifrance_mcp.src.legifrance_client import (
    clamp_page_size,
    empty_search_guidance,
    err,
    format_results,
    get_judilibre_client,
    ok,
)
from legifrance_mcp.utils.pylogger import get_python_logger

logger = get_python_logger()

_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _is_valid_iso_date(value: str) -> bool:
    """Strict YYYY-MM-DD check: zero-padded shape plus a real calendar date."""
    if not _ISO_DATE_RE.match(value):
        return False
    try:
        datetime.strptime(value, "%Y-%m-%d")
        return True
    except ValueError:
        return False


async def rechercher_jurisprudence_judilibre(
    search: str,
    jurisdiction: Optional[List[str]] = None,
    chamber: Optional[List[str]] = None,
    date_start: Optional[str] = None,
    date_end: Optional[str] = None,
    page_size: Optional[int] = None,
) -> Dict[str, Any]:
    """Recherche des décisions de justice via l'API Judilibre.

    TOOL_NAME=rechercher_jurisprudence_judilibre
    DISPLAY_NAME=Recherche de jurisprudence (Judilibre)
    USECASE=Trouver des décisions de justice via Judilibre (Cour de cassation et juridictions du fond), en complément de rechercher_jurisprudence_judiciaire
    INSTRUCTIONS=1. Fournir les termes de recherche, 2. Filtrer par juridiction/chambre/dates si besoin
    INPUT_DESCRIPTION=search (termes, requis et non vide), jurisdiction (liste de juridictions), chamber (liste de chambres), date_start/date_end (YYYY-MM-DD, date_start antérieur à date_end), page_size (max 20 ; l'outil ne renvoie que la première page de résultats et n'expose pas de navigation entre pages)
    OUTPUT_DESCRIPTION=Dictionnaire avec status, décisions formatées en Markdown, et message
    EXAMPLES=rechercher_jurisprudence_judilibre("licenciement sans cause réelle et sérieuse")
    PREREQUISITES=La variable d'environnement JUDILIBRE_API_KEY doit être configurée
    RELATED_TOOLS=rechercher_jurisprudence_judiciaire (source complémentaire)

    I/O-bound operation - uses async def for the underlying Judilibre API call.

    Returns:
        Dict[str, Any]: status, décisions formatées en Markdown, et message.
    """
    try:
        client = get_judilibre_client()
    except ValueError as e:
        return err(
            "rechercher_jurisprudence_judilibre",
            str(e),
            "Configuration Judilibre manquante.",
        )

    try:
        if not search or not search.strip():
            return err(
                "rechercher_jurisprudence_judilibre",
                "search est requis et ne peut pas être vide.",
                "Fournir des termes de recherche.",
            )

        for label, value in (("date_start", date_start), ("date_end", date_end)):
            if value is not None and not _is_valid_iso_date(value):
                return err(
                    "rechercher_jurisprudence_judilibre",
                    f"{label} invalide: {value!r}.",
                    "Format attendu: YYYY-MM-DD (ex: 2024-01-31).",
                )
        if date_start is not None and date_end is not None and date_start >= date_end:
            return err(
                "rechercher_jurisprudence_judilibre",
                f"date_start ({date_start}) doit être antérieur à date_end ({date_end}).",
                "Corriger la plage de dates et relancer la recherche.",
            )

        kwargs: Dict[str, Any] = {}
        if jurisdiction is not None:
            kwargs["jurisdiction"] = jurisdiction
        if chamber is not None:
            kwargs["chamber"] = chamber
        if date_start is not None:
            kwargs["date_start"] = date_start
        if date_end is not None:
            kwargs["date_end"] = date_end
        if page_size is not None:
            kwargs["page_size"] = clamp_page_size(page_size)

        # Blocking network I/O + rate-limit sleeps off the event loop so a
        # throttled call can't freeze the HTTP transport (issue #48).
        results = await run_in_threadpool(
            JudilibreAPI(client).search, search.strip(), **kwargs
        )

        if not results:
            # Issue #86: actionable guidance instead of a bare dead end --
            # retry hints for the filters actually in play, term variants,
            # and redirects to the two Légifrance case-law bases.
            retry: list[str] = [
                "Élargir les termes : moins de mots-clés ou termes plus généraux."
            ]
            if jurisdiction is not None:
                retry.append(
                    "Retirer le filtre jurisdiction pour élargir la recherche."
                )
            if chamber is not None:
                retry.append("Retirer le filtre chamber pour élargir la recherche.")
            if date_start is not None or date_end is not None:
                retry.append("Élargir la plage de dates (date_start/date_end).")
            return ok(
                "rechercher_jurisprudence_judilibre",
                "Aucun résultat.",
                empty_search_guidance(
                    "Aucune décision trouvée pour cette recherche.",
                    search=search,
                    retry=retry,
                    redirects=[
                        "rechercher_jurisprudence_judiciaire (base JURI, décisions "
                        "judiciaires)",
                        "rechercher_jurisprudence_administrative (base CETAT, "
                        "contentieux administratif)",
                        "rechercher_dans_texte_legal (si vous cherchez un texte "
                        "de loi plutôt qu'une décision)",
                    ],
                ),
            )

        return ok(
            "rechercher_jurisprudence_judilibre",
            format_results(results, lambda d: d.to_markdown()),
            f"{len(results)} résultat(s) trouvé(s).",
        )

    except Exception as e:
        logger.error(f"Error in rechercher_jurisprudence_judilibre tool: {e}")
        return err(
            "rechercher_jurisprudence_judilibre",
            str(e),
            "Échec de la recherche de jurisprudence Judilibre.",
        )
