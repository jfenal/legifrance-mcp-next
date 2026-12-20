"""Code search tool for the Legifrance MCP Server.

Searches articles in French legal codes (Code civil, Code du travail, ...)
via pylegifrance.fonds.code.Code.
"""

from typing import Any, Dict, Optional

from pylegifrance.fonds.code import Code
from pylegifrance.models.code.enum import NomCode, TypeChampCode
from pylegifrance.models.constants import EtatJuridique
from starlette.concurrency import run_in_threadpool

from legifrance_mcp.src.legifrance_client import (
    CHAMP_TO_TYPE_CHAMP_CODE,
    VALID_CODE_CHAMPS,
    clamp_page,
    clamp_page_size,
    clamp_proximity,
    err,
    format_article,
    format_results,
    get_legifrance_client,
    ok,
    resolve_code_name,
    resolve_enum_value,
)
from legifrance_mcp.utils.pylogger import get_python_logger

logger = get_python_logger()


async def rechercher_code(
    search: str,
    code_name: str,
    champ: Optional[str] = None,
    proximite: Optional[int] = None,
    page_size: Optional[int] = None,
    page: Optional[int] = None,
    largest_page: bool = False,
    uniquement_en_vigueur: bool = True,
) -> Dict[str, Any]:
    """Recherche des articles juridiques dans les codes de loi français.

    TOOL_NAME=rechercher_code
    DISPLAY_NAME=Recherche dans les codes juridiques
    USECASE=Trouver des articles dans un code juridique français (Code civil, Code du travail, etc.)
    INSTRUCTIONS=1. Fournir les termes de recherche, 2. Indiquer le nom du code, 3. Affiner avec champ/proximite si besoin
    INPUT_DESCRIPTION=search (termes de recherche, requis et non vide), code_name (ex: "Code civil"), champ ("ALL"/"TITLE"/"TABLE"/"NUM_ARTICLE"/"ARTICLE"), proximite (distance max en mots, 1-100), page_size (max 20), page (numéro de page, 1-based, défaut 1), largest_page (utiliser la taille de page maximale), uniquement_en_vigueur (défaut: true, ne renvoie que la version actuellement en vigueur ; mettre à false pour voir aussi les versions historiques/abrogées)
    OUTPUT_DESCRIPTION=Dictionnaire avec status, résultats formatés en Markdown (un article par résultat, URL Légifrance incluse), et message
    EXAMPLES=rechercher_code("pacte civil de solidarité", "Code civil"), rechercher_code("1240", "Code civil", champ="NUM_ARTICLE")
    PREREQUISITES=Connaître le nom du code à interroger
    RELATED_TOOLS=rechercher_dans_texte_legal (pour les lois/décrets hors codes), get_text_history (historique des modifications)

    I/O-bound operation - uses async def for the underlying Légifrance API call.

    Args:
        search: Termes de recherche ou numéro d'article (requis, non vide).
        code_name: Nom du code juridique (ex: "Code civil", "Code du travail").
        champ: Zone de recherche ("ALL", "TITLE", "TABLE", "NUM_ARTICLE", "ARTICLE").
        proximite: Distance maximale en mots entre les termes recherchés (1-100).
        page_size: Nombre de résultats (max 20).
        page: Numéro de page à afficher (1-based, défaut 1).
        largest_page: Utiliser la taille de page maximale (20) plutôt que la valeur par défaut.
        uniquement_en_vigueur: Ne renvoyer que la version actuellement en vigueur de
            chaque article (par défaut), plutôt que toutes les versions historiques.

    Returns:
        Dict[str, Any]: status, résultats formatés en Markdown, et message.
    """
    try:
        if not search or not search.strip():
            return err(
                "rechercher_code",
                "search est requis et ne peut pas être vide.",
                "Fournir des termes de recherche ou un numéro d'article.",
            )

        # Folded matching (case/accent-insensitive), consistent with
        # code_name/type_recherche handling elsewhere (issue #49).
        resolved_champ = None
        if champ is not None:
            resolved_champ = resolve_enum_value(champ, VALID_CODE_CHAMPS)
            if resolved_champ is None:
                return err(
                    "rechercher_code",
                    f"champ invalide: {champ!r}",
                    f"Valeurs valides: {', '.join(VALID_CODE_CHAMPS)}",
                )

        resolved = resolve_code_name(code_name)
        if resolved is None:
            examples = ", ".join(member.value for member in list(NomCode)[:5])
            return err(
                "rechercher_code",
                f"Code juridique inconnu: {code_name!r}",
                f"Exemples de codes valides: {examples}, ...",
            )

        effective_page = clamp_page(page)

        builder = (
            Code(get_legifrance_client()).search().in_code(resolved).with_formatter()
        )
        if uniquement_en_vigueur:
            builder = builder.with_legal_status([EtatJuridique.VIGUEUR])

        if resolved_champ == "NUM_ARTICLE":
            builder = builder.article_number(search.strip())
        else:
            field = (
                CHAMP_TO_TYPE_CHAMP_CODE[resolved_champ]
                if resolved_champ
                else TypeChampCode.ALL
            )
            builder = builder.text(
                search.strip(), in_field=field, proximity=clamp_proximity(proximite)
            )

        effective_page_size = clamp_page_size(20 if largest_page else page_size)
        pagination: Dict[str, Any] = {}
        if effective_page is not None:
            pagination["page_number"] = effective_page
        if effective_page_size:
            pagination["page_size"] = effective_page_size
        if pagination:
            builder = builder.paginate(**pagination)

        # Blocking network I/O + rate-limit sleeps off the event loop so a
        # throttled call can't freeze the HTTP transport (issue #48).
        results = await run_in_threadpool(builder.execute)

        if not results:
            return ok(
                "rechercher_code",
                "Aucun résultat.",
                "Aucun article trouvé pour cette recherche.",
            )

        return ok(
            "rechercher_code",
            format_results(
                results,
                format_article,
                page=effective_page or 1,
                page_size=effective_page_size,
            ),
            f"{len(results)} résultat(s) trouvé(s).",
        )

    except Exception as e:
        logger.error(f"Error in rechercher_code tool: {e}")
        return err(
            "rechercher_code",
            str(e),
            "Échec de la recherche dans le code juridique.",
        )
