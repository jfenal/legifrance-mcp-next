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
    MAX_PAGE_SIZE,
    VALID_CODE_CHAMPS,
    clamp_page,
    clamp_page_size,
    clamp_proximity,
    empty_search_guidance,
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
    INPUT_DESCRIPTION=search (termes de recherche, requis et non vide), code_name (ex: "Code civil"), champ (zone de recherche: "ALL"=tous champs (défaut), "TITLE"=titres/intitulés des articles uniquement, "TABLE"=tables des matières et index, "ARTICLE"=contenu textuel des articles, "NUM_ARTICLE"=numéro d'article exact ex. "L123-4"), proximite (distance max en mots, 1-100), page_size (nombre de résultats, max 20, défaut: la taille maximale), page (numéro de page, 1-based, défaut 1), largest_page (hérité: la taille de page par défaut est déjà la maximale), uniquement_en_vigueur (défaut: true, ne renvoie que la version actuellement en vigueur ; mettre à false pour voir aussi les versions historiques/abrogées)
    OUTPUT_DESCRIPTION=Dictionnaire avec status, résultats formatés en Markdown (un article par résultat, URL Légifrance incluse), et message
    EXAMPLES=rechercher_code("pacte civil de solidarité", "Code civil"), rechercher_code("1240", "Code civil", champ="NUM_ARTICLE")
    PREREQUISITES=Connaître le nom du code à interroger
    RELATED_TOOLS=rechercher_dans_texte_legal (pour les lois/décrets hors codes), get_text_history (historique des modifications)

    I/O-bound operation - uses async def for the underlying Légifrance API call.

    Args:
        search: Termes de recherche ou numéro d'article (requis, non vide).
        code_name: Nom du code juridique (ex: "Code civil", "Code du travail").
        champ: Zone de recherche (issue #88) : "ALL" (défaut) couvre tous
            les champs — titre ET contenu ; "TITLE" ne couvre que les
            titres/intitulés des articles (un terme présent dans le corps
            d'un article n'y sera pas trouvé — utiliser "ALL") ; "TABLE"
            couvre les tables des matières et index ; "ARTICLE" le contenu
            textuel des articles ; "NUM_ARTICLE" un numéro exact (ex.
            "L123-4", normalisation du format automatique).
        proximite: Distance maximale en mots entre les termes recherchés (1-100).
        page_size: Nombre de résultats (max 20, défaut: la taille maximale).
        page: Numéro de page à afficher (1-based, défaut 1).
        largest_page: Conservé pour compatibilité — la taille de page par
            défaut est déjà la maximale (20).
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

        # Always pass explicit pagination: the upstream Code search model
        # defaults to page_size=5, so without this a call without explicit
        # pagination silently truncated at 5 results (issue #47). Defaulting
        # to MAX_PAGE_SIZE also makes largest_page redundant (plain calls now
        # behave like largest_page=True) and lets format_results emit the
        # other-pages hint.
        effective_page_size = clamp_page_size(page_size)
        if effective_page_size is None:
            effective_page_size = MAX_PAGE_SIZE

        # Exception for the legal-status filter: pylegifrance only widens the
        # fetch to 100 candidates when no explicit pagination was requested
        # (it filters abrogated versions out after extraction, so a small
        # page would silently shrink below the requested size). Let the
        # builder widen, then slice to the requested page size ourselves.
        if not uniquement_en_vigueur:
            builder = builder.paginate(
                page_number=effective_page or 1, page_size=effective_page_size
            )

        # Blocking network I/O + rate-limit sleeps off the event loop so a
        # throttled call can't freeze the HTTP transport (issue #48).
        results = await run_in_threadpool(builder.execute)
        if uniquement_en_vigueur:
            start = ((effective_page or 1) - 1) * effective_page_size
            results = list(results or [])[start : start + effective_page_size]

        if not results:
            # Issue #86: actionable guidance instead of a bare dead end --
            # retry hints for the filters actually in play, term variants,
            # redirects to sibling tools, and the non-codified-acts note.
            retry: list[str] = [
                "Élargir les termes : moins de mots-clés ou termes plus généraux."
            ]
            if resolved_champ == "NUM_ARTICLE":
                retry.append(
                    "NUM_ARTICLE recherche un numéro d'article exact : pour "
                    "retrouver un article par son contenu, relancer sans champ "
                    '(ou champ="ALL").'
                )
            elif resolved_champ not in (None, "ALL"):
                retry.append('Élargir le champ de recherche (champ="ALL").')
            if proximite is not None:
                retry.append("Retirer ou augmenter proximite.")
            if uniquement_en_vigueur:
                retry.append(
                    "Passer uniquement_en_vigueur=false pour inclure les "
                    "versions historiques ou abrogées."
                )
            return ok(
                "rechercher_code",
                "Aucun résultat.",
                empty_search_guidance(
                    "Aucun article trouvé pour cette recherche.",
                    search=(None if resolved_champ == "NUM_ARTICLE" else search),
                    retry=retry,
                    redirects=[
                        "rechercher_dans_texte_legal (lois et décrets hors codes)",
                        "rechercher_jurisprudence_judiciaire ou "
                        "rechercher_jurisprudence_administrative (jurisprudence)",
                        "lister_articles (parcourir la table des matières du code)",
                    ],
                    note=(
                        "NB : les arrêtés municipaux et départementaux, ainsi "
                        "que les autres actes administratifs non codifiés, ne "
                        "sont pas couverts par la recherche dans les codes."
                    ),
                ),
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
