"""Shared pylegifrance client construction and response-shaping helpers.

Ported from the standalone legifrance-mcp project (jfenal/legifrance-mcp),
rewritten to read configuration from this template's Settings instead of
os.getenv() directly.
"""

import unicodedata
from typing import Any, Dict, Sequence

import simplemma
from pylegifrance import ApiConfig, LegifranceClient
from pylegifrance.config import (
    PROD_API_URL,
    PROD_TOKEN_URL,
    SANDBOX_API_URL,
    SANDBOX_TOKEN_URL,
)
from pylegifrance.fonds.judilibre import (
    JUDILIBRE_PROD_URL,
    JUDILIBRE_SANDBOX_URL,
    JudilibreClient,
)
from pylegifrance.fonds.juri import JuriAPI
from pylegifrance.models.code.enum import NomCode, TypeChampCode
from pylegifrance.models.generated.model import TypeChamp, TypeRecherche
from pylegifrance.models.juri.constants import SortOptions
from pylegifrance.models.juri.search import SearchRequest as JuriSearchRequest

from legifrance_mcp.src.rate_limit import (
    judilibre_limiter,
    legifrance_limiter,
    wrap_with_rate_limit,
)
from legifrance_mcp.src.settings import secret_is_set, settings
from legifrance_mcp.utils.pylogger import get_python_logger

logger = get_python_logger()

_legifrance_client: LegifranceClient | None = None
_judilibre_client: JudilibreClient | None = None

_JUDILIBRE_URLS = {"sandbox": JUDILIBRE_SANDBOX_URL, "production": JUDILIBRE_PROD_URL}


def _api_config() -> ApiConfig:
    client_secret = settings.LEGIFRANCE_OAUTH_SECRET
    # secret_is_set(): a SecretStr is always truthy, so a bare truthiness check
    # would let a configured-but-empty secret (SecretStr("")) reach PISTE as an
    # opaque auth error. The explicit `is None` clause keeps the type checker able
    # to narrow client_secret to SecretStr before we unwrap it below (it cannot
    # infer that from secret_is_set(), which only reports a bool).
    if (
        not settings.LEGIFRANCE_OAUTH_ID
        or not secret_is_set(client_secret)
        or client_secret is None
    ):
        raise ValueError(
            "LEGIFRANCE_OAUTH_ID et LEGIFRANCE_OAUTH_SECRET doivent être définis"
        )
    token_url, api_url = (
        (SANDBOX_TOKEN_URL, SANDBOX_API_URL)
        if settings.PISTE_ENV == "sandbox"
        else (PROD_TOKEN_URL, PROD_API_URL)
    )
    return ApiConfig(
        client_id=settings.LEGIFRANCE_OAUTH_ID,
        client_secret=client_secret.get_secret_value(),
        token_url=token_url,
        api_url=api_url,
    )


def get_legifrance_client() -> LegifranceClient:
    """Construit le client Légifrance authentifié directement via PISTE.

    Le client est mis en cache (une seule fois par process) pour que le
    jeton OAuth sous-jacent soit réellement réutilisé d'un appel d'outil à
    l'autre, plutôt que renouvelé à chaque appel.
    """
    global _legifrance_client
    if _legifrance_client is None:
        client = LegifranceClient(_api_config())
        # Enforce the shared 2 req/s PISTE quota at the HTTP boundary, so
        # every Légifrance-backed tool (and every HTTP request a single
        # tool call makes) draws from the same sliding window.
        client.call_api = wrap_with_rate_limit(client.call_api, legifrance_limiter)
        _legifrance_client = client
    return _legifrance_client


def get_judilibre_client() -> JudilibreClient:
    """Construit le client Judilibre authentifié via PISTE.

    Mis en cache une seule fois par process. Réutilise les identifiants
    PISTE de LEGIFRANCE_OAUTH_ID/SECRET, et dérive l'URL Judilibre
    sandbox/production du même PISTE_ENV que le client Légifrance plutôt
    que de rester figée en sandbox.
    """
    global _judilibre_client
    if _judilibre_client is None:
        api_key = settings.JUDILIBRE_API_KEY
        # get_secret_value(): a SecretStr is always truthy, so `not api_key`
        # alone would let a configured-but-empty key through.
        if not api_key or not api_key.get_secret_value():
            raise ValueError("JUDILIBRE_API_KEY doit être défini")
        api_url = _JUDILIBRE_URLS.get(settings.PISTE_ENV, JUDILIBRE_SANDBOX_URL)
        client = JudilibreClient(
            _api_config(), key_id=api_key.get_secret_value(), api_url=api_url
        )
        # Judilibre has the looser 20 req/s PISTE quota, but it gets its
        # own shared window so concurrent Judilibre calls still can't
        # overshoot it.
        client.get = wrap_with_rate_limit(client.get, judilibre_limiter)
        _judilibre_client = client
    return _judilibre_client


def _fold(value: str) -> str:
    """Case- and accent-insensitive normalization.

    E.g. "Code pénal" and "code penal" both fold to "code penal".
    """
    decomposed = unicodedata.normalize("NFKD", value.strip().casefold())
    return "".join(c for c in decomposed if not unicodedata.combining(c))


def resolve_code_name(raw: str) -> NomCode | None:
    """Résout un nom de code saisi par l'appelant vers un membre de NomCode.

    Comparaison insensible à la casse et aux accents sur la valeur
    officielle (ex: "code civil" ou "Code penal" -> NomCode.CC / NomCode.CPD).
    Retourne None si aucun code ne correspond.
    """
    normalized = _fold(raw)
    for member in NomCode:
        if _fold(member.value) == normalized:
            return member
    return None


MAX_RESULTS_PER_RESPONSE = 10
MAX_PAGE_SIZE = 20
MAX_CHARS_PER_RESULT = 4000
MAX_CHARS_SINGLE_DOCUMENT = 8000

_TYPE_RECHERCHE_MAP = {
    # Legacy values from the old dassignies.law proxy that the underlying
    # pylegifrance TypeRecherche enum doesn't accept.
    "EXPRESSION_EXACTE": "EXACTE",
    "AU_MOINS_UN_MOT": "UN_DES_MOTS",
}


def normalize_type_recherche(value: str | None) -> str | None:
    """Maps legacy type_recherche values to pylegifrance's canonical ones."""
    if value is None:
        return None
    return _TYPE_RECHERCHE_MAP.get(value, value)


def is_valid_type_recherche(value: str) -> bool:
    """True if value (or its legacy alias) maps to a valid TypeRecherche."""
    return normalize_type_recherche(value) in VALID_TYPES_RECHERCHE


def type_recherche_error(value: str) -> str:
    """Actionable rejection message for an invalid type_recherche value."""
    return (
        f"type_recherche invalide: {value!r}. Valeurs valides: "
        f"{', '.join(VALID_TYPES_RECHERCHE)}"
    )


def search_term_variants(search: str, limit: int = 3) -> list[str]:
    """Alternative formulations to suggest after an empty search (issue #86).

    Generates deterministic edits only -- word broadening (dropping the
    first/last word), a two-word reorder, and lemma reduction of the last
    word only -- never invents a plural. Reuses _fold so
    suggestions never repeat the caller's own wording, or each other, under
    a case/accent variant (the "near-miss" guard), and caps the list to keep
    the guidance short.
    """
    tokens = search.split()
    candidates: list[str] = []
    if len(tokens) >= 3:
        candidates.append(" ".join(tokens[1:]))
        candidates.append(" ".join(tokens[:-1]))
    elif len(tokens) == 2:
        candidates.append(" ".join([tokens[1], tokens[0]]))
    if tokens:
        # The head noun of a French query is normally the last word; reducing
        # it to its lemma broadens the search ("mesures" -> "mesure") without
        # mangling invariables: simplemma lemmatizes "recours", "procès" and
        # "tiers" to themselves, and the dedup guard below drops any candidate
        # that restates the caller's wording.
        lemma = simplemma.lemmatize(tokens[-1], lang="fr")
        candidates.append(" ".join(tokens[:-1] + [lemma]))

    seen = {_fold(search)}
    variants: list[str] = []
    for candidate in candidates:
        key = _fold(candidate)
        if key in seen:
            continue
        seen.add(key)
        variants.append(candidate)
        if len(variants) == limit:
            break
    return variants


def empty_search_guidance(
    base_message: str,
    *,
    search: str | None = None,
    retry: Sequence[str] = (),
    redirects: Sequence[str] = (),
    note: str | None = None,
) -> str:
    """Builds the actionable empty-result message shared by the search tools.

    A bare "Aucun résultat." left callers with no signal on what to try next
    (issue #86: a dozen keyword variants, all dead ends). Composes, in order:
    the tool's own empty-result sentence, retry hints, fold-deduplicated
    search-term variants, redirects to sibling tools, and an optional note.
    Returns ``base_message`` unchanged when there is nothing actionable to
    add -- the ``result`` field of the response is untouched either way.
    """
    variants = search_term_variants(search) if search else []
    if not retry and not variants and not redirects and not note:
        return base_message

    lines = [base_message, "", "Pistes pour relancer :"]
    for hint in retry:
        lines.append(f"- {hint}")
    if variants:
        quoted = ", ".join(f"« {variant} »" for variant in variants)
        lines.append(
            f"- Essayer d'autres formulations (synonymes, ordre des mots) : {quoted}."
        )
    if redirects:
        lines.append(f"- Outils voisins : {', '.join(redirects)}.")
    if note:
        lines.append("")
        lines.append(note)
    return "\n".join(lines)


def ok(operation: str, result: str, message: str) -> Dict[str, Any]:
    """Builds the standard success result dict shared by every tool.

    Preserves the exact shape tools have always returned:
    ``{status, operation, result, message}`` in that order.
    """
    return {
        "status": "success",
        "operation": operation,
        "result": result,
        "message": message,
    }


def err(operation: str, error: str, message: str) -> Dict[str, Any]:
    """Builds the standard error result dict shared by every tool.

    Preserves the exact shape tools have always returned:
    ``{status, operation, error, message}`` in that order.
    """
    return {
        "status": "error",
        "operation": operation,
        "error": error,
        "message": message,
    }


def format_article(article: Any) -> str:
    """Formats a single Code article as Markdown.

    Shared by the search tools and get_article -- previously a private
    cross-module import.
    """
    lines = [f"## {article.code_name or ''} — art. {article.number}".strip()]
    if article.title:
        lines.append(f"**Titre**: {article.title}")
    if article.legal_status:
        lines.append(f"**État**: {article.legal_status}")
    if article.version_date:
        lines.append(f"**Version du**: {article.version_date.strftime('%d/%m/%Y')}")
    if article.url:
        lines.append(f"**URL**: {article.url}")
    lines.append("")
    if article.content:
        lines.append(article.content)
    return "\n".join(lines)


def truncate(text: str, limit: int = MAX_CHARS_PER_RESULT) -> str:
    """Caps a single result's length to stay within an LLM caller's context budget.

    Rather than inlining arbitrarily large content (full rulings, whole
    laws) unbounded.
    """
    if len(text) <= limit:
        return text
    return (
        text[:limit]
        + "\n\n*(contenu tronqué — affinez votre recherche pour un résultat plus précis)*"
    )


def format_results(
    results: list,
    to_text,
    page: int | None = None,
    page_size: int | None = None,
) -> str:
    """Formats a list of results as Markdown, bounded in count and size.

    Caps both the number of results and each result's length so a broad
    search doesn't flood the calling LLM's context budget. A single
    result gets the larger single-document budget instead of the
    per-result one, since there's no sibling result to leave room for.

    When ``page``/``page_size`` are provided (paginated searches), the
    hidden-results note also states which page is shown and that more
    pages may exist, so the caller knows it can ask for the next one.
    """
    limited = results[:MAX_RESULTS_PER_RESPONSE]
    limit = MAX_CHARS_SINGLE_DOCUMENT if len(limited) == 1 else MAX_CHARS_PER_RESULT
    parts = [truncate(to_text(item), limit) for item in limited]
    output = "\n\n---\n\n".join(parts)
    remaining = len(results) - len(limited)
    if remaining > 0:
        output += (
            f"\n\n*({remaining} résultat(s) supplémentaire(s) non affiché(s) "
            "— affinez votre recherche pour réduire le nombre de résultats"
        )
        if page is not None:
            output += f", page {page} affichée"
            if page_size is not None and page_size >= MAX_RESULTS_PER_RESPONSE:
                output += ", d'autres pages peuvent exister (utilisez page pour les consulter)"
        output += ")*"
    return output


def clamp_page_size(value: int | None) -> int | None:
    """Clamps a caller-requested page_size to [1, MAX_PAGE_SIZE].

    A single tool call can't request more than MAX_PAGE_SIZE results, and
    a zero/negative page_size is always a caller mistake (upstream models
    enforce ge=1), so it is raised to the minimum instead of passing
    through.
    """
    if value is None:
        return None
    return max(1, min(value, MAX_PAGE_SIZE))


# Légifrance's JURI search model itself constrains proximity to [1, 100]
# (Ge=1/Le=100); the other search models accept anything, where negative
# or absurd values are always a caller mistake. Clamped uniformly.
MAX_PROXIMITE = 100


def clamp_proximity(value: int | None) -> int | None:
    """Clamps a caller-requested proximity to [1, MAX_PROXIMITE]."""
    if value is None:
        return None
    return max(1, min(value, MAX_PROXIMITE))


# Page numbers are 1-based. Unlike page_size/proximity (silently clamped
# because the upstream models enforce ranges), an invalid page is always a
# caller mistake with no sensible fallback -- rejected with an actionable
# message instead of being silently corrected.
def clamp_page(value: int | None) -> int | None:
    """Validates a caller-requested 1-based page number.

    Returns ``value`` unchanged when valid (or ``None``), raises
    ``ValueError`` otherwise. bool is explicitly rejected as a caller
    mistake (``isinstance(True, int)`` would otherwise let it through).
    """
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"page invalide: {value!r}. Un entier >= 1 est attendu.")
    if value < 1:
        raise ValueError(f"page invalide: {value}. Le numéro de page commence à 1.")
    return value


# Pass-through mapping to the API's typeChamp values, verified against
# pylegifrance's TypeChampCode semantics (issue #88): ALL = title AND
# article content, TITLE = article titles/rubrics only (a term found in an
# article body will NOT match under TITLE -- use ALL), TABLE = tables of
# contents/indexes, ARTICLE = article textual content.
CHAMP_TO_TYPE_CHAMP_CODE = {
    "ALL": TypeChampCode.ALL,
    "TITLE": TypeChampCode.TITLE,
    "TABLE": TypeChampCode.TABLE,
    "ARTICLE": TypeChampCode.ARTICLE,
}

# champ values accepted by rechercher_code: the four mapped above plus
# NUM_ARTICLE, which is handled by the article_number() builder method.
VALID_CODE_CHAMPS = [*CHAMP_TO_TYPE_CHAMP_CODE, "NUM_ARTICLE"]

# Valid champ values for Loda text search (rechercher_dans_texte_legal).
VALID_LODA_CHAMPS = [member.value for member in TypeChamp]

# Canonical TypeRecherche values shared by the JURI and Loda search models.
VALID_TYPES_RECHERCHE = [member.value for member in TypeRecherche]

# Valid sort values for JURI searches (pylegifrance SortOptions). Note the
# RELEVANCE member's value is PERTINENCE, which is what the wire API and
# the tool INPUT_DESCRIPTION advertise.
VALID_SORT_OPTIONS = [member.value for member in SortOptions]


def resolve_enum_value(raw: str, valid_values: list[str]) -> str | None:
    """Case- and accent-insensitive match of a caller-provided enum-like value.

    Shared by the champ/sort allowlists (issue #49: a case-sensitive
    allowlist rejects valid-looking enum values while code_name and
    type_recherche are folded elsewhere). Returns the canonical value on
    match, None otherwise -- same contract as resolve_code_name, but
    against a list of canonical strings rather than enum members.
    """
    normalized = _fold(raw)
    for value in valid_values:
        if _fold(value) == normalized:
            return value
    return None


# Historical tool parameter names differ from pylegifrance's own
# JuriSearchRequest field names. Shared by both JURI tools (JURI judicial
# and CETAT administrative) -- the fond-specific extras extend this base.
JURI_ARG_MAP = {
    "search": "search",
    "sort": "sort",
    "champ": "field",
    "type_recherche": "search_type",
    "proximite": "proximity",
    "page_size": "page_size",
    "page": "page_number",
    "juri_keys": "keys",
}


def search_juri(
    fond: str,
    operation: str,
    arguments: Dict[str, Any],
    arg_map: Dict[str, str] | None = None,
    search_error_message: str = "Fournir des termes de recherche.",
    failure_message: str = "Échec de la recherche de jurisprudence.",
) -> Dict[str, Any]:
    """Shared JURI/CETAT search plumbing for both jurisprudence tools.

    ``arguments`` uses the historical tool parameter names (mapped to
    pylegifrance's JuriSearchRequest fields via ``arg_map``, which extends
    JURI_ARG_MAP with fond-specific entries). Validation failures and
    exceptions both come back as the standard error dict; success comes
    back formatted via format_results.
    """
    effective_map = {**JURI_ARG_MAP, **(arg_map or {})}
    search = arguments.get("search")
    if not search or not str(search).strip():
        return err(
            operation,
            "search est requis et ne peut pas être vide.",
            search_error_message,
        )

    type_recherche = arguments.get("type_recherche")
    if type_recherche is not None and not is_valid_type_recherche(type_recherche):
        return err(
            operation,
            type_recherche_error(type_recherche),
            "Corriger type_recherche et relancer la recherche.",
        )

    try:
        page = clamp_page(arguments.get("page"))
        kwargs: Dict[str, Any] = {
            new_key: arguments[old_key]
            for old_key, new_key in effective_map.items()
            if arguments.get(old_key) is not None
        }
        # Validate sort/champ against the allowlists instead of letting an
        # invalid value surface as a raw pydantic error inside the err dict
        # (issue #50 -- the pattern issue #25 rejected for type_recherche).
        # Folded matching, like code_name/type_recherche elsewhere.
        if "sort" in kwargs:
            resolved_sort = resolve_enum_value(kwargs["sort"], VALID_SORT_OPTIONS)
            if resolved_sort is None:
                return err(
                    operation,
                    f"sort invalide: {kwargs['sort']!r}",
                    f"Valeurs valides: {', '.join(VALID_SORT_OPTIONS)}",
                )
            kwargs["sort"] = resolved_sort
        if "field" in kwargs:
            resolved_champ = resolve_enum_value(kwargs["field"], VALID_LODA_CHAMPS)
            if resolved_champ is None:
                return err(
                    operation,
                    f"champ invalide: {kwargs['field']!r}",
                    f"Valeurs valides: {', '.join(VALID_LODA_CHAMPS)}",
                )
            kwargs["field"] = resolved_champ
        if "search_type" in kwargs:
            kwargs["search_type"] = normalize_type_recherche(kwargs["search_type"])
        if "proximity" in kwargs:
            kwargs["proximity"] = clamp_proximity(kwargs["proximity"])
        if page is not None:
            kwargs["page_number"] = page
        # JuriSearchRequest.fetch_all is never read by JuriAPI.search();
        # request the largest single page instead. The upstream model
        # default is 5, which silently truncates the first page and hides
        # that more pages exist (issue #47) -- default to the largest page
        # so a plain search sees a full first page.
        if arguments.get("largest_page"):
            kwargs["page_size"] = MAX_PAGE_SIZE
        elif "page_size" in kwargs:
            kwargs["page_size"] = clamp_page_size(kwargs["page_size"])
        else:
            kwargs["page_size"] = MAX_PAGE_SIZE

        query = JuriSearchRequest(fond=fond, **kwargs)
        results = JuriAPI(get_legifrance_client()).search(query)

        if not results:
            # Issue #86: turn the empty-result dead end into actionable
            # guidance -- retry hints for the filters actually in play,
            # term variants, and a redirect to the sibling fond.
            retry: list[str] = [
                "Élargir les termes : moins de mots-clés ou termes plus généraux."
            ]
            # JuriSearchRequest defaults field to ALL with no broadening
            # fallback, so an explicit champ="ALL" is already the widest
            # option -- only suggest removing a genuinely narrower field.
            if "field" in kwargs and kwargs["field"] != "ALL":
                retry.append("Retirer le filtre champ pour élargir la recherche.")
            search_type = kwargs.get("search_type")
            if search_type is not None and search_type != "UN_DES_MOTS":
                retry.append(
                    'Relâcher type_recherche (ex. "UN_DES_MOTS", ou le retirer).'
                )
            if "proximity" in kwargs:
                retry.append("Retirer ou augmenter proximite.")
            if "publication_bulletin" in kwargs:
                retry.append("Retirer le filtre publication_bulletin.")
            if "juridiction_judiciaire" in kwargs:
                retry.append("Retirer le filtre juridiction_judiciaire.")
            sibling = (
                "rechercher_jurisprudence_administrative (contentieux administratif)"
                if fond == "JURI"
                else "rechercher_jurisprudence_judiciaire (juridiction judiciaire)"
            )
            return ok(
                operation,
                "Aucun résultat.",
                empty_search_guidance(
                    "Aucune décision trouvée pour cette recherche.",
                    search=str(search).strip(),
                    retry=retry,
                    redirects=[
                        sibling,
                        "rechercher_jurisprudence_judilibre (source complémentaire)",
                        "rechercher_dans_texte_legal (si vous cherchez un texte "
                        "de loi plutôt qu'une décision)",
                    ],
                ),
            )

        return ok(
            operation,
            format_results(
                results,
                lambda d: d.to_markdown(),
                page=page or 1,
                page_size=kwargs.get("page_size"),
            ),
            f"{len(results)} résultat(s) trouvé(s).",
        )

    except Exception as e:
        logger.error(f"Error in {operation} tool: {e}")
        return err(operation, str(e), failure_message)
