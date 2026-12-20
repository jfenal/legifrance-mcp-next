"""Legal text history tool for the Legifrance MCP Server.

Reports the modification history (articles created, modified, repealed) of
a legal text via pylegifrance.fonds.loda.Loda.
"""

from typing import Any, Dict

from pylegifrance.fonds.loda import Loda
from pylegifrance.models.loda.search import SearchRequest as LodaSearchRequest
from starlette.concurrency import run_in_threadpool

from legifrance_mcp.src.legifrance_client import (
    MAX_CHARS_SINGLE_DOCUMENT,
    err,
    get_legifrance_client,
    ok,
    truncate,
)
from legifrance_mcp.utils.pylogger import get_python_logger

logger = get_python_logger()

_NO_IMPACT_SENTINEL = "Aucun impact disponible."


class AmbiguousTextError(Exception):
    """Raised when a text_id matches several Loda texts with no exact match.

    Carries the candidate list so the caller can report it back and the
    agent can retry with an exact id instead of silently getting the
    history of a homonymous text.
    """

    def __init__(self, text_id: str, candidates: list[str]):
        """Record the ambiguous id and the candidate ids offered to the caller."""
        self.candidates = candidates
        summary = "; ".join(candidates)
        super().__init__(
            f"Plusieurs textes correspondent à {text_id!r}: {summary}. "
            "Relancer avec l'identifiant exact (id) du texte visé."
        )


def _resolve_loda_text(loda: Loda, text_id: str):
    """Résout text_id vers le TexteLoda complet correspondant.

    Accepte aussi bien un identifiant LEGITEXT/JORFTEXT direct (passé tel
    quel à .fetch()) qu'un numéro "AAAA-NUMERO" (ex: "78-17"), qui doit
    d'abord être résolu via une recherche -- .fetch() seul ne l'accepte pas.
    """
    try:
        texte = loda.fetch(text_id)
        if texte is not None:
            return texte
    except Exception:
        # text_id not matching the LEGITEXT/JORFTEXT shape .fetch() expects
        # (e.g. "78-17") is an expected outcome here, not a real failure --
        # fall through to resolving it via search instead.
        pass

    # From here on, a failure is a real backend problem (auth, network,
    # 5xx), not "this text doesn't exist" -- let it propagate so the caller
    # can report it distinctly from an actual empty result.
    matches = loda.search(LodaSearchRequest(text_id=text_id))
    if not matches:
        return None

    # Prefer an unambiguous resolution: an exact id match first, then a
    # single match, then a title that contains the requested number.
    # Anything else (multiple homonymous candidates) raises rather than
    # silently returning the history of the wrong text.
    exact_ids = [m.id for m in matches if m.id == text_id]
    if exact_ids and exact_ids[0] is not None:
        return loda.fetch(exact_ids[0])

    if len(matches) == 1:
        matched_id = matches[0].id
        if matched_id is None:
            # The search did find the text, but exposed no id to fetch its
            # full record with. Returning None here would report "Aucun
            # résultat" for a text that exists (issue #55) -- surface it as
            # a resolvable failure instead, so the caller can retry with a
            # direct LEGITEXT/JORFTEXT identifier.
            raise ValueError(
                f"Identifiant (id) absent du résultat de recherche pour {text_id!r}: "
                "impossible de récupérer le texte. Relancer avec un identifiant "
                "LEGITEXT/JORFTEXT direct."
            )
        return loda.fetch(matched_id)

    titled = [m for m in matches if m.titre and text_id in m.titre]
    if len(titled) == 1 and titled[0].id is not None:
        return loda.fetch(titled[0].id)

    candidates = [f"{m.id or '?'} — {m.titre or 'titre inconnu'}" for m in matches]
    raise AmbiguousTextError(text_id, candidates)


async def get_text_history(text_id: str) -> Dict[str, Any]:
    """Retourne l'historique des modifications apportées par un texte légal.

    TOOL_NAME=get_text_history
    DISPLAY_NAME=Historique d'un texte légal
    USECASE=Connaître les versions successives d'un texte et les articles qu'il a créés/modifiés/abrogés
    INSTRUCTIONS=1. Fournir le numéro du texte (ex "78-17" ou un identifiant LEGITEXT)
    INPUT_DESCRIPTION=text_id (numéro du texte, ex: "78-17")
    OUTPUT_DESCRIPTION=Dictionnaire avec status, rapport Markdown (versions + articles créés/modifiés/abrogés), et message
    EXAMPLES=get_text_history("78-17")
    PREREQUISITES=None
    RELATED_TOOLS=rechercher_dans_texte_legal (pour retrouver le texte initialement)

    I/O-bound operation - uses async def for the underlying Légifrance API call.

    Returns:
        Dict[str, Any]: status, rapport formaté en Markdown, et message.
    """
    try:
        # Constructed inside the try so a missing-credentials ValueError
        # follows the same dict-with-status convention as every other
        # failure instead of escaping the tool.
        loda = Loda(get_legifrance_client())
        # Blocking network I/O (fetch + search) off the event loop so a
        # throttled call can't freeze the HTTP transport (issue #48).
        texte = await run_in_threadpool(_resolve_loda_text, loda, text_id)
    except Exception as exc:
        return err(
            "get_text_history",
            str(exc),
            "Erreur lors de la consultation du texte.",
        )

    if texte is None:
        return ok(
            "get_text_history",
            "Aucun résultat.",
            "Aucun texte trouvé pour cet identifiant.",
        )

    try:
        sections = []

        versions_error: Exception | None = None
        try:
            versions = await run_in_threadpool(texte.versions)
        except Exception as exc:
            # consult/loda/versions is a separate API call from the text
            # fetch itself and can fail independently (observed live: a 403
            # even when the text fetches fine) -- the rest of the report
            # still stands on its own, so this degrades instead of failing
            # the tool. The degradation is stated in the report so the
            # agent can tell "one version" from "endpoint failed".
            versions = []
            versions_error = exc
            logger.warning(f"get_text_history: versions() failed for {text_id}: {exc}")
        if versions:
            lines = ["## Versions"]
            for version in versions:
                start = (
                    version.date_debut.strftime("%d/%m/%Y")
                    if version.date_debut
                    else "?"
                )
                end = (
                    version.date_fin.strftime("%d/%m/%Y")
                    if version.date_fin
                    else "en cours"
                )
                lines.append(f"- {start} → {end} ({version.etat or '?'})")
            sections.append("\n".join(lines))
        elif versions_error is not None:
            sections.append("## Versions\n\n_(historique des versions indisponible)_")

        report = texte.format_modifications_report()
        if report.strip() == _NO_IMPACT_SENTINEL:
            report = texte.to_markdown()
        sections.append(report)

        return ok(
            "get_text_history",
            truncate("\n\n---\n\n".join(sections), MAX_CHARS_SINGLE_DOCUMENT),
            "Historique récupéré avec succès.",
        )

    except Exception as e:
        logger.error(f"Error in get_text_history tool: {e}")
        return err(
            "get_text_history",
            str(e),
            "Échec de la récupération de l'historique.",
        )
