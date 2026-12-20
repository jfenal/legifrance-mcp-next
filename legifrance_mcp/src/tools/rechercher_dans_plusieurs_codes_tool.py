"""Cross-code search tool for the Legifrance MCP Server.

Searches the same query across several legal codes at once so a caller can
discover where a notion actually lives (issue #87): a concept phrased against
one code frequently has its answer in another (CGCT, Code de l'environnement,
...). Either an explicit list of candidate codes or a curated default set of
major codes is swept, and the hits are grouped per code.
"""

from typing import Any, Dict, List, Optional

from pylegifrance.fonds.code import Code
from pylegifrance.models.code.enum import NomCode, TypeChampCode
from pylegifrance.models.constants import EtatJuridique
from starlette.concurrency import run_in_threadpool

from legifrance_mcp.src.legifrance_client import (
    MAX_CHARS_SINGLE_DOCUMENT,
    empty_search_guidance,
    err,
    get_legifrance_client,
    ok,
    resolve_code_name,
    truncate,
)
from legifrance_mcp.utils.pylogger import get_python_logger

logger = get_python_logger()

# Curated default sweep set (issue #87): domain-diverse major codes, chosen
# so a general legal question has a good chance of hitting its code without
# the caller naming it. Override with code_names to narrow or widen the sweep.
DEFAULT_CODE_NAMES = [
    "Code civil",
    "Code pénal",
    "Code de procédure pénale",
    "Code du travail",
    "Code de commerce",
    "Code de la consommation",
    "Code de la route",
    "Code de l'environnement",
    "Code général des collectivités territoriales",
    "Code des transports",
]

# Exploration, not exhaustiveness: each code costs one API request under the
# shared 2 req/s PISTE limiter, so the sweep caps per-code hits and points the
# caller at rechercher_code for the full picture.
MAX_HITS_PER_CODE = 5
MAX_TITLE_CHARS = 120
# Review finding: sweeping every NomCode member would mean 70+ API calls and
# an oversized response; cap explicit lists and truncate the rendered output
# like the other document-returning tools.
MAX_CODES_PER_SWEEP = 20
# Outage guard: lazy OAuth plus the per-request retry layer can multiply one
# dead API into many calls; two consecutive per-code failures across distinct
# codes mean the whole sweep is down, so stop instead of burning the quota.
MAX_CONSECUTIVE_FAILURES = 2


def _truncate_title(title: str) -> str:
    """Caps a title to keep the grouped output compact."""
    if len(title) <= MAX_TITLE_CHARS:
        return title
    return title[:MAX_TITLE_CHARS].rstrip() + "…"


def _render_grouped(
    sweep: List[tuple[NomCode, List[Any]]],
) -> tuple[str, int, int]:
    """Renders per-code hit groups; returns (markdown, codes_with_hits, total).

    Deliberately compact (number + truncated title + URL) rather than reusing
    format_article's richer shape (état, version date, preview): the sweep is
    an exploration aid, and the docstring redirects the caller to
    rechercher_code for the full picture.
    """
    sections: List[str] = []
    codes_with_hits = 0
    total = 0
    for code, articles in sweep:
        if not articles:
            continue
        codes_with_hits += 1
        total += len(articles)
        lines = [f"## {code.value} — {len(articles)} résultat(s)"]
        for article in articles:
            title = _truncate_title(article.title) if article.title else "(sans titre)"
            lines.append(f"- **{article.number}** — {title}")
            if article.url:
                lines.append(f"  {article.url}")
        sections.append("\n".join(lines))
    output = "\n\n".join(sections)
    if sections:
        output += (
            f"\n\n*{codes_with_hits} code(s) avec des résultats sur "
            f"{len(sweep)} code(s) recherché(s) — {total} article(s) au total.*"
        )
    return output, codes_with_hits, total


async def rechercher_dans_plusieurs_codes(
    search: str,
    code_names: Optional[List[str]] = None,
    uniquement_en_vigueur: bool = True,
) -> Dict[str, Any]:
    """Recherche la même requête dans plusieurs codes juridiques à la fois.

    TOOL_NAME=rechercher_dans_plusieurs_codes
    DISPLAY_NAME=Recherche multi-codes
    USECASE=Découvrir dans quel(s) code(s) juridiques se trouve une notion : la même recherche est lancée dans une liste de codes candidats (par défaut un ensemble prédéfini de 10 codes majeurs) et les résultats sont groupés par code
    INSTRUCTIONS=1. Fournir les termes de recherche, 2. Optionnel: restreindre ou élargir les codes interrogés (code_names, max 20 par passe), 3. Optionnel: uniquement_en_vigueur=false pour inclure les versions abrogées
    INPUT_DESCRIPTION=search (termes de recherche, requis et non vide), code_names (liste de noms de codes à interroger, optionnel — défaut: ensemble prédéfini de 10 codes majeurs), uniquement_en_vigueur (défaut: true, ne recherche que dans les articles en vigueur)
    OUTPUT_DESCRIPTION=Dictionnaire avec status, résultats groupés par code en Markdown (numéro, titre, URL), et message
    EXAMPLES=rechercher_dans_plusieurs_codes("coupure moteur"), rechercher_dans_plusieurs_codes("stationnement interdit", code_names=["Code de la route", "Code de la voirie routière"])
    PREREQUISITES=None
    RELATED_TOOLS=rechercher_code (recherche approfondie et paginée dans un code identifié), lister_articles (parcourir la table des matières d'un code), rechercher_dans_texte_legal (lois et décrets hors codes)

    I/O-bound operation - blocking pylegifrance calls are wrapped in
    run_in_threadpool (issue #48). Un code dont la requête échoue (erreur
    transitoire) est ignoré et listé dans la sortie ; les résultats des
    autres codes sont conservés.

    Chaque code interrogé coûte une requête API : le rate limiter partagé
    (2 req/s, quota PISTE par application) s'applique, donc une passe
    complète sur les 10 codes par défaut prend environ 5 secondes. Le
    résultat est échantillonné (MAX_HITS_PER_CODE par code) : pour l'exhaustivité
    sur un code identifié, relancer rechercher_code avec pagination.

    Args:
        search: Termes de recherche (requis, non vide).
        code_names: Liste de noms de codes à interroger (casse/accents
            tolérés, doublons ignorés, max 20 par passe). None = ensemble
            prédéfini par défaut (10 codes majeurs).
        uniquement_en_vigueur: Ne recherche que dans les articles en vigueur
            (par défaut), plutôt que d'inclure les versions abrogées.

    Returns:
        Dict[str, Any]: status, résultats groupés par code en Markdown, et message.
    """
    operation = "rechercher_dans_plusieurs_codes"
    try:
        if not search or not search.strip():
            return err(
                operation,
                "search est requis et ne peut pas être vide.",
                "Fournir des termes de recherche.",
            )

        raw_names = code_names if code_names is not None else DEFAULT_CODE_NAMES
        if len(raw_names) > MAX_CODES_PER_SWEEP:
            return err(
                operation,
                f"code_names dépasse la limite de {MAX_CODES_PER_SWEEP} codes "
                f"par passe (reçu: {len(raw_names)}).",
                "Découper la recherche en plusieurs passes, ou interroger les "
                "codes un par un avec rechercher_code.",
            )
        resolved_codes: List[NomCode] = []
        unknown: List[str] = []
        for raw_name in raw_names:
            resolved = resolve_code_name(raw_name)
            if resolved is None:
                unknown.append(raw_name)
            elif resolved not in resolved_codes:
                resolved_codes.append(resolved)
        examples = ", ".join(member.value for member in list(NomCode)[:5])
        if unknown:
            return err(
                operation,
                "Code(s) juridique(s) inconnu(s): "
                + ", ".join(repr(name) for name in unknown),
                f"Exemples de codes valides: {examples}, ...",
            )
        if not resolved_codes:
            return err(
                operation,
                "Aucun code juridique à interroger (code_names vide).",
                "Fournir au moins un nom de code valide, ou omettre code_names "
                f"pour le jeu par défaut. Exemples: {examples}, ...",
            )

        client = get_legifrance_client()
        # Code.search() returns a fresh builder per call, so the wrapper can be
        # hoisted without per-code state leaking between queries.
        code_api = Code(client)
        sweep: List[tuple[NomCode, List[Any]]] = []
        failures: List[tuple[NomCode, str]] = []
        consecutive_failures = 0
        for index, code in enumerate(resolved_codes):
            # Per-code fault tolerance (review finding): one transient failure
            # must not discard the results already fetched for the other codes.
            try:
                builder = code_api.search().in_code(code).with_formatter()
                if uniquement_en_vigueur:
                    # Review finding: with_legal_status makes pylegifrance
                    # widen the internal page size, but the legal-status
                    # filter is applied AFTER extraction
                    # (pylegifrance/fonds/code.py), so paginating here would
                    # cap pre-filter extraction at MAX_HITS_PER_CODE and let
                    # abrogated extracts consume those slots. Let execute()
                    # fetch and filter, then slice.
                    builder = builder.with_legal_status([EtatJuridique.VIGUEUR])
                    builder = builder.text(search.strip(), in_field=TypeChampCode.ALL)
                    results = await run_in_threadpool(builder.execute)
                    articles = list(results or [])[:MAX_HITS_PER_CODE]
                else:
                    builder = builder.text(
                        search.strip(), in_field=TypeChampCode.ALL
                    ).paginate(page_number=1, page_size=MAX_HITS_PER_CODE)
                    results = await run_in_threadpool(builder.execute)
                    articles = list(results or [])
                sweep.append((code, articles))
                consecutive_failures = 0
            except Exception as e:
                logger.warning(f"{operation}: query failed for {code.value}: {e}")
                failures.append((code, str(e)))
                consecutive_failures += 1
                # Outage guard (review finding): stop instead of walking the
                # whole list against a dead API; the rest are reported as
                # unqueried rather than attempted.
                if consecutive_failures >= MAX_CONSECUTIVE_FAILURES and index + 1 < len(
                    resolved_codes
                ):
                    for skipped in resolved_codes[index + 1 :]:
                        failures.append(
                            (
                                skipped,
                                "recherche interrompue après des échecs "
                                "consécutifs sur d'autres codes",
                            )
                        )
                    break

        if failures and len(failures) == len(resolved_codes):
            return err(
                operation,
                f"Échec de la recherche dans les codes interrogés "
                f"({len(failures)} code(s)).",
                f"Première erreur: {failures[0][1]}. Relancer la recherche, "
                "ou interroger les codes un par un avec rechercher_code.",
            )

        if not any(articles for _, articles in sweep):
            if failures:
                searched = ", ".join(code.value for code, _ in sweep)
                base_message = (
                    f"Aucun article trouvé dans {len(sweep)} code(s) "
                    f"interrogé(s) ({searched})."
                )
                note_parts = [
                    "NB : la recherche a échoué sur "
                    + ", ".join(code.value for code, _ in failures)
                    + " — relancer ces codes séparément."
                ]
            else:
                searched = ", ".join(code.value for code in resolved_codes)
                base_message = (
                    f"Aucun article trouvé dans {len(resolved_codes)} code(s) "
                    f"recherché(s) ({searched})."
                )
                note_parts = []
            note_parts.append(
                "NB : les arrêtés municipaux et départementaux, ainsi "
                "que les autres actes administratifs non codifiés, ne "
                "sont pas couverts par la recherche dans les codes."
            )
            return ok(
                operation,
                "Aucun résultat.",
                empty_search_guidance(
                    base_message,
                    search=search,
                    retry=[
                        "Élargir les termes : moins de mots-clés ou termes plus généraux.",
                    ],
                    redirects=[
                        "rechercher_dans_texte_legal (lois et décrets hors codes)",
                        "rechercher_jurisprudence_judiciaire ou "
                        "rechercher_jurisprudence_administrative (jurisprudence)",
                        "lister_articles (parcourir la table des matières d'un code)",
                    ],
                    note="\n".join(note_parts),
                ),
            )

        output, codes_with_hits, total = _render_grouped(sweep)
        output = truncate(output, MAX_CHARS_SINGLE_DOCUMENT)
        if failures:
            output += (
                "\n\n*Codes non interrogés (erreur): "
                + ", ".join(code.value for code, _ in failures)
                + " — relancer ces codes avec rechercher_code.*"
            )
        scanned = len(resolved_codes) - len(failures)
        message = (
            f"{total} article(s) trouvé(s) dans {codes_with_hits} code(s) "
            f"sur {scanned}."
        )
        if failures:
            message += (
                f" {len(failures)} code(s) non interrogé(s) (erreur) — voir la note."
            )
        return ok(operation, output, message)

    except Exception as e:
        logger.error(f"Error in {operation} tool: {e}")
        return err(operation, str(e), "Échec de la recherche multi-codes.")
