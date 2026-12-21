"""Article-enumeration tool for the Legifrance MCP Server.

Enumerates the articles of a legal code -- optionally scoped to a section via
an article-number prefix (e.g. "R318") -- in a single request, by fetching the
code's table of contents (/consult/code without sctCid) instead of brute-forcing
get_article calls one by one (issue #85).
"""

import re
from datetime import UTC, datetime
from typing import Any, Dict

from pylegifrance.fonds.code import Code
from pylegifrance.models.code.enum import NomCode
from pylegifrance.models.generated.model import ConsultArticle, ConsultSection
from starlette.concurrency import run_in_threadpool

from legifrance_mcp.src.legifrance_client import (
    MAX_CHARS_SINGLE_DOCUMENT,
    MAX_PAGE_SIZE,
    clamp_page,
    clamp_page_size,
    err,
    get_legifrance_client,
    ok,
    resolve_code_name,
    truncate,
)
from legifrance_mcp.utils.pylogger import get_python_logger

logger = get_python_logger()


def _flatten_toc(
    sections: list[ConsultSection] | None,
    path: tuple[str, ...],
) -> list[tuple[tuple[str, ...], ConsultArticle]]:
    """Depth-first flattening of the table-of-contents section tree.

    Each entry is ``(section_title_path, article)``; the path holds the titles
    of the sections the article sits under, outermost first (an article
    directly under the code root gets an empty path). A section's own articles
    come before its nested sub-sections, approximating document order.
    """
    entries: list[tuple[tuple[str, ...], ConsultArticle]] = []
    for section in sections or []:
        section_path = path + ((section.title,) if section.title else ())
        for article in section.articles or []:
            entries.append((section_path, article))
        entries.extend(_flatten_toc(section.sections, section_path))
    return entries


_ARTICLE_NUMBER_DOT_RE = re.compile(r"^([A-Za-z]+)\.\s*(.+)$")


def _normalize_article_number(number: str) -> str:
    """Strips the dot/space between a leading letter and digits.

    "L. 1121-1" -> "L1121-1", so a caller passing section="R. 318" still
    matches "R318-1" numbers. Mirrors pylegifrance's own normalizer for
    API-bound numbers, but reimplemented locally rather than importing its
    private ``_normalize_article_number`` symbol. Numbers without a
    leading letter prefix (e.g. "787 B") are returned unchanged, which
    keeps the "787" prefix matching "787 B" below working.
    """
    number = number.strip()
    match = _ARTICLE_NUMBER_DOT_RE.match(number)
    if match:
        return match.group(1) + match.group(2).replace(" ", "")
    return number


def _matches_prefix(num: str | None, prefix: str) -> bool:
    """True when an article number matches a section prefix.

    Strict separator rule: the number must equal the prefix exactly or start
    with ``prefix`` followed by ``-`` or a space. That matches "R318" against
    "R318-1" (chapter scope) and "787" against "787 B", while avoiding false
    positives like prefix "R318" matching a hypothetical "R3180-1". Both the
    number and the prefix are normalized first, so "R. 318" also matches.
    """
    if not num:
        return False
    candidate = _normalize_article_number(num).casefold()
    return (
        candidate == prefix
        or candidate.startswith(prefix + "-")
        or candidate.startswith(prefix + " ")
    )


def _render_entries(
    code_title: str,
    section: str | None,
    entries: list[tuple[tuple[str, ...], ConsultArticle]],
    start_index: int,
    total: int,
) -> str:
    """Formats one page of flattened entries as Markdown.

    Consecutive entries sharing a section path are grouped under a single
    ``###`` heading so a whole chapter doesn't repeat its path on every line.
    """
    header = f"## {code_title}"
    if section and section.strip():
        header += f" — préfixe « {section.strip()} »"
    lines = [header]
    current_path: tuple[str, ...] | None = None
    index = start_index
    for path, article in entries:
        if path != current_path:
            lines.append("")
            lines.append(f"### {' › '.join(path) if path else '(articles racines)'}")
            current_path = path
        index += 1
        parts = [f"{index}. **{article.num or '?'}**"]
        if article.etat:
            parts.append(f"({article.etat})")
        if article.surtitre:
            parts.append(f"— {article.surtitre}")
        lines.append(" ".join(parts))
    lines.append("")
    lines.append(
        f"*Articles {start_index + 1}-{start_index + len(entries)} sur {total}*"
    )
    return "\n".join(lines)


async def lister_articles(
    code_name: str,
    section: str | None = None,
    page: int | None = None,
    page_size: int | None = None,
    include_abrogated: bool = False,
) -> Dict[str, Any]:
    """Énumère les articles d'un code juridique, en un seul appel.

    TOOL_NAME=lister_articles
    DISPLAY_NAME=Liste des articles d'un code
    USECASE=Énumérer les articles d'un code (ou d'un chapitre via un préfixe de numéro) pour vérifier exhaustivement son contenu sans appeler get_article article par article
    INSTRUCTIONS=1. Fournir le nom du code (ex: "Code de la route"), 2. Optionnel: un préfixe de section (ex: "R318" pour tous les articles R318-1 à R318-n, "L221-1" pour un article précis), 3. Optionnel: page/page_size pour paginer
    INPUT_DESCRIPTION=code_name (nom du code), section (préfixe de numéro d'article, optionnel), page (1-based, défaut 1), page_size (max 20, défaut: la taille maximale), include_abrogated (inclure les articles abrogés, défaut False)
    OUTPUT_DESCRIPTION=Dictionnaire avec status, liste Markdown des numéros d'articles groupés par section avec état juridique, et message
    EXAMPLES=lister_articles("Code de la route", section="R318"), lister_articles("Code civil", page=2)
    PREREQUISITES=Connaître le nom du code. Utile pour vérifier ce que contient un chapitre entier (ex: aucun article ne couvre-t-il la notion cherchée ?)
    RELATED_TOOLS=get_article (récupérer le texte complet d'un article listé ici), rechercher_code (recherche plein texte quand le numéro n'est pas connu)

    I/O-bound operation - blocking pylegifrance calls are wrapped in
    run_in_threadpool (issue #48).

    Récupère la table des matières du code (/consult/code sans sctCid : une
    seule requête pour tout le code), l'aplatit récursivement, filtre option-
    nellement par préfixe de numéro d'article, puis pagine côté client.
    Contrairement à rechercher_code (recherche plein texte échantillonnée),
    la table des matières est exhaustive : c'est le bon outil pour vérifier
    qu'aucun article d'un chapitre ne couvre une notion.

    Args:
        code_name: Nom du code juridique (ex: "Code civil", "Code de la route").
        section: Préfixe de numéro d'article (ex: "R318", "L221-1") pour
            restreindre l'énumération à une section/chapitre. None liste tout
            le code.
        page: Numéro de page à afficher (1-based, défaut 1).
        page_size: Nombre d'articles par page (max 20, défaut: la taille
            maximale).
        include_abrogated: Inclure les articles abrogés de la table des
            matières (défaut False : structure en vigueur uniquement).

    Returns:
        Dict[str, Any]: status, liste d'articles formatée en Markdown, et message.
    """
    try:
        resolved = resolve_code_name(code_name)
        if resolved is None:
            examples = ", ".join(member.value for member in list(NomCode)[:5])
            return err(
                "lister_articles",
                f"Code juridique inconnu: {code_name!r}",
                f"Exemples de codes valides: {examples}, ...",
            )

        effective_page = clamp_page(page) or 1
        effective_page_size = clamp_page_size(page_size) or MAX_PAGE_SIZE

        client = get_legifrance_client()
        code = Code(client)
        # _resolve_code_cid is pylegifrance's only name -> LEGITEXT resolution
        # path (get_article relies on it internally too); fetch_code needs the
        # LEGITEXT id. Exact-title match against /list/code.
        cid = await run_in_threadpool(code._resolve_code_cid, resolved.value)

        # The table of contents is date-parameterised by the API; today's
        # date gives the structure currently in force.
        today = datetime.now(UTC).strftime("%Y-%m-%d")
        fetcher = code.fetch_code(cid).include_abrogated(include_abrogated)
        code_model = await run_in_threadpool(fetcher.at, today)

        entries = _flatten_toc(code_model.sections, ())
        entries.extend(((), article) for article in code_model.articles or [])

        if section and section.strip():
            prefix = _normalize_article_number(section).casefold()
            entries = [
                (path, article)
                for path, article in entries
                if _matches_prefix(article.num, prefix)
            ]

        code_title = code_model.title or resolved.value

        if not entries:
            if section and section.strip():
                hint = (
                    f"Aucun article de {code_title} ne correspond au préfixe "
                    f"« {section.strip()} ». Appelez l'outil sans préfixe pour "
                    "lister tous les numéros du code."
                )
                if not include_abrogated:
                    hint += (
                        " L'article peut exister en version abrogée : relancez "
                        "avec include_abrogated=true."
                    )
                return ok("lister_articles", "Aucun résultat.", hint)
            return ok("lister_articles", "Aucun résultat.", "Aucun article trouvé.")

        total = len(entries)
        start = (effective_page - 1) * effective_page_size
        if start >= total:
            return ok(
                "lister_articles",
                "Aucun résultat.",
                f"Page {effective_page} hors limites ({total} article(s) au total).",
            )

        page_entries = entries[start : start + effective_page_size]
        output = _render_entries(code_title, section, page_entries, start, total)
        truncated = truncate(output, MAX_CHARS_SINGLE_DOCUMENT)
        end = start + len(page_entries)
        if truncated != output:
            # The size cap cut the list short: claiming every article on this
            # page was "affiché" would overcount what the caller can see.
            message = (
                f"{len(page_entries)} article(s) listés ({start + 1}-{end} sur "
                f"{total}) — affichage tronqué (limite de taille) ; consultez "
                "get_article article par article."
            )
        else:
            message = (
                f"{len(page_entries)} article(s) affiché(s) "
                f"({start + 1}-{end} sur {total})."
            )
            if end < total:
                message += (
                    f" Page {effective_page} affichée — d'autres articles "
                    "existent, utilisez page pour les consulter."
                )

        return ok("lister_articles", truncated, message)

    except Exception as e:
        # clamp_page rejects invalid page numbers; _resolve_code_cid raises
        # ValueError when /list/code cannot resolve the code title at all.
        # Both are caller/API contract failures -- unlike get_article there is
        # no article-level "not found" here (empty results go through the ok
        # paths above), so a single catch-all handler covers every failure.
        logger.error(f"Error in lister_articles tool: {e}")
        return err(
            "lister_articles",
            str(e),
            "Échec de l'énumération des articles.",
        )
