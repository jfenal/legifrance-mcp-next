"""Tests for the Légifrance/Judilibre search tools.

Ported from the standalone legifrance-mcp project (jfenal/legifrance-mcp),
adapted to this template's dict-return tool convention.
"""

import inspect
import re
from datetime import datetime
from typing import Any, Dict
from unittest.mock import MagicMock, patch

import pytest
from pydantic import SecretStr
from pylegifrance.models.code.enum import NomCode, TypeChampCode
from pylegifrance.models.code.models import Code as CodeModel
from pylegifrance.models.generated.model import ConsultArticle

from legifrance_mcp.src.legifrance_client import resolve_code_name
from legifrance_mcp.src.tools.get_article_tool import get_article
from legifrance_mcp.src.tools.get_text_history_tool import (
    AmbiguousTextError,
    _resolve_loda_text,
    get_text_history,
)
from legifrance_mcp.src.tools.lister_articles_tool import lister_articles
from legifrance_mcp.src.tools.rechercher_code_tool import rechercher_code
from legifrance_mcp.src.tools.rechercher_dans_plusieurs_codes_tool import (
    DEFAULT_CODE_NAMES,
    MAX_CODES_PER_SWEEP,
    MAX_HITS_PER_CODE,
    rechercher_dans_plusieurs_codes,
)
from legifrance_mcp.src.tools.rechercher_judilibre_tool import (
    rechercher_jurisprudence_judilibre,
)
from legifrance_mcp.src.tools.rechercher_jurisprudence_administrative_tool import (
    rechercher_jurisprudence_administrative,
)
from legifrance_mcp.src.tools.rechercher_jurisprudence_tool import (
    rechercher_jurisprudence_judiciaire,
)
from legifrance_mcp.src.tools.rechercher_texte_legal_tool import (
    rechercher_dans_texte_legal,
)


@pytest.fixture(autouse=True)
def piste_credentials(monkeypatch):
    """Settings is a singleton read at import time, so monkeypatch.setenv()
    alone wouldn't reach it -- patch the attribute on the specific object
    legifrance_client holds a reference to (not "the current
    legifrance_mcp.src.settings.settings", which test_basic.py's
    importlib.reload(settings_mod) can rebind to a disconnected instance)."""
    from legifrance_mcp.src import legifrance_client

    monkeypatch.setattr(legifrance_client.settings, "LEGIFRANCE_OAUTH_ID", "id")
    monkeypatch.setattr(
        legifrance_client.settings, "LEGIFRANCE_OAUTH_SECRET", SecretStr("secret")
    )


class TestRechercherCode:
    async def test_unknown_code_name_returns_clear_error(self):
        result = await rechercher_code(search="contrat", code_name="Pas un code")
        assert result["status"] == "error"
        assert "Pas un code" in result["error"]

    async def test_no_results_returns_explicit_message(self):
        with patch(
            "legifrance_mcp.src.tools.rechercher_code_tool.Code"
        ) as mock_code_cls:
            (
                mock_code_cls.return_value.search.return_value.in_code.return_value.with_formatter.return_value.with_legal_status.return_value.text.return_value.execute.return_value
            ) = []
            result = await rechercher_code(search="zzzzz", code_name="Code civil")
        assert result["status"] == "success"
        assert result["result"] == "Aucun résultat."

    async def test_empty_result_returns_actionable_guidance(self):
        """Issue #86: the dead end must tell the caller what to try next --
        retry hints, term variants, sibling tools, and the non-codified-acts
        note."""
        with patch(
            "legifrance_mcp.src.tools.rechercher_code_tool.Code"
        ) as mock_code_cls:
            (
                mock_code_cls.return_value.search.return_value.in_code.return_value.with_formatter.return_value.with_legal_status.return_value.text.return_value.execute.return_value
            ) = []
            result = await rechercher_code(
                search="coupure moteur", code_name="Code de la route"
            )
        assert result["result"] == "Aucun résultat."
        assert "Pistes pour relancer" in result["message"]
        assert "moteur coupure" in result["message"]
        assert "arrêtés" in result["message"]
        assert "lister_articles" in result["message"]
        assert "rechercher_dans_texte_legal" in result["message"]

    async def test_num_article_empty_result_mentions_the_exact_match_constraint(self):
        with patch(
            "legifrance_mcp.src.tools.rechercher_code_tool.Code"
        ) as mock_code_cls:
            (
                mock_code_cls.return_value.search.return_value.in_code.return_value.with_formatter.return_value.with_legal_status.return_value.article_number.return_value.execute.return_value
            ) = []
            result = await rechercher_code(
                search="zzzzz", code_name="Code civil", champ="NUM_ARTICLE"
            )
        assert "NUM_ARTICLE" in result["message"]
        assert "exact" in result["message"]

    async def test_all_champ_empty_result_does_not_suggest_switching_to_all(self):
        """champ="ALL" is already the widest field filter -- the retry hint
        must not tell the caller to switch to it."""
        with patch(
            "legifrance_mcp.src.tools.rechercher_code_tool.Code"
        ) as mock_code_cls:
            builder = mock_code_cls.return_value.search.return_value.in_code.return_value.with_formatter.return_value.with_legal_status.return_value
            builder.text.return_value.execute.return_value = []
            result = await rechercher_code(
                search="zzzzz", code_name="Code civil", champ="ALL"
            )
        assert "Élargir le champ de recherche" not in result["message"]

    async def test_num_article_search_has_no_term_variants(self):
        """NUM_ARTICLE takes an article number, not free text -- word-order
        variants of it are noise."""
        with patch(
            "legifrance_mcp.src.tools.rechercher_code_tool.Code"
        ) as mock_code_cls:
            builder = mock_code_cls.return_value.search.return_value.in_code.return_value.with_formatter.return_value.with_legal_status.return_value
            builder.article_number.return_value.execute.return_value = []
            result = await rechercher_code(
                search="1240 L", code_name="Code civil", champ="NUM_ARTICLE"
            )
        assert "Essayer d'autres formulations" not in result["message"]

    async def test_empty_result_suggests_including_abrogated_versions(self):
        with patch(
            "legifrance_mcp.src.tools.rechercher_code_tool.Code"
        ) as mock_code_cls:
            (
                mock_code_cls.return_value.search.return_value.in_code.return_value.with_formatter.return_value.with_legal_status.return_value.text.return_value.execute.return_value
            ) = []
            result = await rechercher_code(
                search="coupure moteur", code_name="Code civil"
            )
        assert "uniquement_en_vigueur=false" in result["message"]

    async def test_returns_formatted_articles_on_success(self):
        article = MagicMock(
            code_name="Code civil",
            number="1240",
            title="De la responsabilité",
            legal_status="VIGUEUR",
            url="https://www.legifrance.gouv.fr/codes/article_lc/LEGIARTI000006438834",
            content="Tout fait quelconque de l'homme...",
            version_date=datetime(2020, 1, 1),
        )
        with patch(
            "legifrance_mcp.src.tools.rechercher_code_tool.Code"
        ) as mock_code_cls:
            (
                mock_code_cls.return_value.search.return_value.in_code.return_value.with_formatter.return_value.with_legal_status.return_value.text.return_value.execute.return_value
            ) = [article]
            result = await rechercher_code(
                search="responsabilité", code_name="Code civil", champ="ARTICLE"
            )
        assert result["status"] == "success"
        assert "1240" in result["result"]
        assert "01/01/2020" in result["result"]

    async def test_resolve_code_name_is_accent_tolerant(self):
        with patch(
            "legifrance_mcp.src.tools.rechercher_code_tool.Code"
        ) as mock_code_cls:
            (
                mock_code_cls.return_value.search.return_value.in_code.return_value.with_formatter.return_value.with_legal_status.return_value.text.return_value.execute.return_value
            ) = []
            result = await rechercher_code(search="x", code_name="Code penal")
        assert result["status"] == "success"

    async def test_proximite_is_forwarded_to_text_builder(self):
        with patch(
            "legifrance_mcp.src.tools.rechercher_code_tool.Code"
        ) as mock_code_cls:
            builder = mock_code_cls.return_value.search.return_value.in_code.return_value.with_formatter.return_value.with_legal_status.return_value
            builder.text.return_value.execute.return_value = []
            await rechercher_code(
                search="bail commercial", code_name="Code civil", proximite=3
            )
        assert builder.text.call_args.kwargs["proximity"] == 3

    async def test_num_article_champ_uses_article_number_builder(self):
        with patch(
            "legifrance_mcp.src.tools.rechercher_code_tool.Code"
        ) as mock_code_cls:
            builder = mock_code_cls.return_value.search.return_value.in_code.return_value.with_formatter.return_value.with_legal_status.return_value
            builder.article_number.return_value.execute.return_value = []
            await rechercher_code(
                search="1240", code_name="Code civil", champ="NUM_ARTICLE"
            )
        builder.article_number.assert_called_once_with("1240")

    async def test_champ_is_folded_case_insensitively(self):
        """Issue #49: champ matching is case/accent-insensitive, like
        code_name/type_recherche elsewhere -- "title" resolves to TITLE."""
        with patch(
            "legifrance_mcp.src.tools.rechercher_code_tool.Code"
        ) as mock_code_cls:
            builder = mock_code_cls.return_value.search.return_value.in_code.return_value.with_formatter.return_value.with_legal_status.return_value
            builder.text.return_value.execute.return_value = []
            await rechercher_code(search="x", code_name="Code civil", champ="title")
        assert builder.text.call_args.kwargs["in_field"] == TypeChampCode.TITLE

    async def test_page_size_hint_shown_for_paginated_results(self):
        """Issue #53: format_results now receives page_size, so the
        other-pages hint appears for rechercher_code too."""
        article = MagicMock()
        article.content = "Contenu de l'article."
        with patch(
            "legifrance_mcp.src.tools.rechercher_code_tool.Code"
        ) as mock_code_cls:
            builder = mock_code_cls.return_value.search.return_value.in_code.return_value.with_formatter.return_value.with_legal_status.return_value
            builder.text.return_value.execute.return_value = [article] * 12
            result = await rechercher_code(
                search="x", code_name="Code civil", page_size=20
            )
        assert "page 1 affichée" in result["result"]
        assert "d'autres pages peuvent exister" in result["result"]

    async def test_largest_page_uses_max_page_size(self):
        with patch(
            "legifrance_mcp.src.tools.rechercher_code_tool.Code"
        ) as mock_code_cls:
            builder = mock_code_cls.return_value.search.return_value.in_code.return_value.with_formatter.return_value
            builder.text.return_value.paginate.return_value.execute.return_value = []
            await rechercher_code(
                search="x",
                code_name="Code civil",
                largest_page=True,
                uniquement_en_vigueur=False,
            )
        builder.text.return_value.paginate.assert_called_once_with(
            page_number=1, page_size=20
        )

    async def test_rechercher_code_vigueur_skips_explicit_paginate(self):
        """Pylegifrance only widens the fetch to 100 candidates when no
        explicit pagination was requested; with a legal-status filter, an
        explicit .paginate() would cap the pre-filter fetch and silently
        shrink results, so the vigueur branch lets the builder widen and
        slices to the requested page size afterwards."""
        with patch(
            "legifrance_mcp.src.tools.rechercher_code_tool.Code"
        ) as mock_code_cls:
            builder = mock_code_cls.return_value.search.return_value.in_code.return_value.with_formatter.return_value.with_legal_status.return_value
            builder.text.return_value.execute.return_value = [MagicMock()] * 25
            with patch(
                "legifrance_mcp.src.tools.rechercher_code_tool.format_results",
                return_value="formatted",
            ) as mock_format:
                result = await rechercher_code(search="x", code_name="Code civil")
        builder.text.return_value.paginate.assert_not_called()
        assert len(mock_format.call_args.args[0]) == 20
        assert result["status"] == "success"

    async def test_unexpected_exception_returns_error_dict(self):
        with patch(
            "legifrance_mcp.src.tools.rechercher_code_tool.Code",
            side_effect=RuntimeError("boom"),
        ):
            result = await rechercher_code(search="x", code_name="Code civil")
        assert result["status"] == "error"
        assert "boom" in result["error"]

    async def test_vigueur_page_two_returns_the_next_slice(self):
        """page=2 must not silently re-return page 1's results.

        The vigueur branch never calls .paginate() (see the test above), so
        pagination has to happen client-side on the widened result set;
        slicing with a page-aware offset (instead of always taking the
        first page_size items) is what actually makes page=2 differ.
        """
        with patch(
            "legifrance_mcp.src.tools.rechercher_code_tool.Code"
        ) as mock_code_cls:
            builder = mock_code_cls.return_value.search.return_value.in_code.return_value.with_formatter.return_value.with_legal_status.return_value
            items = [MagicMock() for _ in range(25)]
            builder.text.return_value.execute.return_value = items
            with patch(
                "legifrance_mcp.src.tools.rechercher_code_tool.format_results",
                return_value="formatted",
            ) as mock_format:
                result = await rechercher_code(
                    search="x", code_name="Code civil", page=2, page_size=20
                )
        shown = mock_format.call_args.args[0]
        assert shown == items[20:25]
        assert result["status"] == "success"

    async def test_defaults_to_vigueur_only_results(self):
        with patch(
            "legifrance_mcp.src.tools.rechercher_code_tool.Code"
        ) as mock_code_cls:
            with_formatter = mock_code_cls.return_value.search.return_value.in_code.return_value.with_formatter.return_value
            builder = with_formatter.with_legal_status.return_value
            builder.text.return_value.execute.return_value = []
            await rechercher_code(search="x", code_name="Code civil")
        with_formatter.with_legal_status.assert_called_once()
        (statuses,) = with_formatter.with_legal_status.call_args.args
        assert [s.value for s in statuses] == ["VIGUEUR"]

    async def test_uniquement_en_vigueur_false_skips_the_filter(self):
        with patch(
            "legifrance_mcp.src.tools.rechercher_code_tool.Code"
        ) as mock_code_cls:
            with_formatter = mock_code_cls.return_value.search.return_value.in_code.return_value.with_formatter.return_value
            with_formatter.text.return_value.paginate.return_value.execute.return_value = []
            await rechercher_code(
                search="x", code_name="Code civil", uniquement_en_vigueur=False
            )
        with_formatter.with_legal_status.assert_not_called()


class TestGetArticle:
    async def test_unknown_code_name_returns_clear_error(self):
        result = await get_article(code_name="Pas un code", num="1")
        assert result["status"] == "error"
        assert "Pas un code" in result["error"]

    async def test_article_not_found_returns_explicit_message(self):
        with patch("legifrance_mcp.src.tools.get_article_tool.Code") as mock_code_cls:
            mock_code_cls.return_value.get_article.side_effect = ValueError(
                "Article 9999 non trouvé dans Code civil"
            )
            result = await get_article(code_name="Code civil", num="9999")
        assert result["status"] == "success"
        assert result["result"] == "Aucun résultat."
        assert "9999" in result["message"]

    async def test_returns_formatted_article_on_success(self):
        article = MagicMock(
            code_name="Code civil",
            number="1134",
            title=None,
            legal_status="VIGUEUR",
            url="https://www.legifrance.gouv.fr/codes/article_lc/LEGIARTI000032041008",
            content="Les contrats légalement formés...",
            version_date=datetime(2016, 10, 1),
        )
        with patch("legifrance_mcp.src.tools.get_article_tool.Code") as mock_code_cls:
            mock_code_cls.return_value.get_article.return_value = article
            result = await get_article(code_name="Code civil", num="1134")
        assert result["status"] == "success"
        assert "1134" in result["result"]
        assert "VIGUEUR" in result["result"]
        assert "01/10/2016" in result["result"]

    async def test_resolve_code_name_is_accent_tolerant(self):
        with patch("legifrance_mcp.src.tools.get_article_tool.Code") as mock_code_cls:
            mock_code_cls.return_value.get_article.side_effect = ValueError(
                "non trouvé"
            )
            result = await get_article(code_name="Code penal", num="1")
        assert result["status"] == "success"
        mock_code_cls.return_value.get_article.assert_called_once_with(
            "Code pénal", "1"
        )

    async def test_unexpected_exception_returns_error_dict(self):
        with patch(
            "legifrance_mcp.src.tools.get_article_tool.Code",
            side_effect=RuntimeError("boom"),
        ):
            result = await get_article(code_name="Code civil", num="1")
        assert result["status"] == "error"
        assert "boom" in result["error"]

    async def test_truncates_long_article_output(self):
        article = MagicMock(
            code_name="Code civil",
            number="1",
            title=None,
            legal_status="VIGUEUR",
            url="https://example.org",
            content="x" * 20000,
            version_date=None,
        )
        with patch("legifrance_mcp.src.tools.get_article_tool.Code") as mock_code_cls:
            mock_code_cls.return_value.get_article.return_value = article
            result = await get_article(code_name="Code civil", num="1")
        assert result["status"] == "success"
        assert "tronqué" in result["result"]
        assert len(result["result"]) < 20000

    async def test_non_not_found_valueerror_is_reported_as_error(self):
        with patch("legifrance_mcp.src.tools.get_article_tool.Code") as mock_code_cls:
            mock_code_cls.return_value.get_article.side_effect = ValueError(
                "Code juridique introuvable: Code civil"
            )
            result = await get_article(code_name="Code civil", num="1")
        assert result["status"] == "error"
        assert "introuvable" in result["error"]


def _build_code_model():
    """Synthetic Code de la route table of contents: one chapter with 3
    articles + a nested sub-section with 2, a sibling chapter (whose numbers
    are a prefix false-positive trap for "R318"), and one root article.
    Document order after flattening: R318-1..3, R318-4..5, R3180-1..2, 1.

    Built via model_validate on plain dicts (the real API path) because the
    generated models expose aliased required parameters to type checkers."""

    def article(num, etat="VIGUEUR", surtitre=None):
        return ConsultArticle.model_validate(
            {"num": num, "etat": etat, "surtitre": surtitre}
        )

    return CodeModel.model_validate(
        {
            "id": "LEGITEXT000006074228",
            "title": "Code de la route",
            "sections": [
                {
                    "title": "Chapitre VIII : Energie, émissions polluantes et nuisances",
                    "articles": [
                        article("R318-1", surtitre="Objet"),
                        article("R318-2"),
                        article("R318-3", etat="ABROGE"),
                    ],
                    "sections": [
                        {
                            "title": "Sous-section 1 : Dispositions générales",
                            "articles": [article("R318-4"), article("R318-5")],
                        }
                    ],
                },
                {
                    "title": "Chapitre IX : Faux et fraudes",
                    "articles": [article("R3180-1"), article("R3180-2")],
                },
            ],
            "articles": [article("1")],
        }
    )


def _patch_code(mock_code_cls, code_model=None):
    """Wires the mocked Code class: _resolve_code_cid + the
    fetch_code().include_abrogated().at() chain. Returns the fetcher mock."""
    mock_code_cls.return_value._resolve_code_cid.return_value = "LEGITEXT000006074228"
    fetcher = mock_code_cls.return_value.fetch_code.return_value
    fetcher.include_abrogated.return_value.at.return_value = (
        code_model if code_model is not None else _build_code_model()
    )
    return fetcher


class TestListerArticles:
    TOOL = "legifrance_mcp.src.tools.lister_articles_tool.Code"

    async def test_unknown_code_name_returns_clear_error(self):
        result = await lister_articles(code_name="Pas un code")
        assert result["status"] == "error"
        assert "Pas un code" in result["error"]

    async def test_lists_all_articles_grouped_by_section(self):
        with patch(self.TOOL) as mock_code_cls:
            _patch_code(mock_code_cls)
            result = await lister_articles(code_name="Code de la route")
        assert result["status"] == "success"
        for num in ("R318-1", "R318-2", "R318-3", "R318-4", "R318-5", "R3180-1"):
            assert num in result["result"]
        assert "Chapitre VIII" in result["result"]
        assert "Sous-section 1" in result["result"]
        assert "(ABROGE)" in result["result"]
        assert "— Objet" in result["result"]
        assert "sur 8" in result["result"]

    async def test_section_prefix_filters_chapter_without_false_positives(self):
        with patch(self.TOOL) as mock_code_cls:
            _patch_code(mock_code_cls)
            result = await lister_articles(code_name="Code de la route", section="R318")
        assert result["status"] == "success"
        assert "R318-1" in result["result"]
        assert "R318-5" in result["result"]
        assert "R3180-1" not in result["result"]
        assert "sur 5" in result["result"]

    async def test_section_prefix_can_be_a_full_article_number(self):
        with patch(self.TOOL) as mock_code_cls:
            _patch_code(mock_code_cls)
            result = await lister_articles(
                code_name="Code de la route", section="R318-2"
            )
        assert result["status"] == "success"
        assert "R318-2" in result["result"]
        assert "R318-1" not in result["result"]
        assert "sur 1" in result["result"]

    async def test_pagination_slices_and_hints_next_page(self):
        with patch(self.TOOL) as mock_code_cls:
            _patch_code(mock_code_cls)
            result = await lister_articles(
                code_name="Code de la route", page=2, page_size=3
            )
        assert result["status"] == "success"
        # Document order: R318-1..3, R318-4..5, R3180-1..2, 1 -> page 2 = 4-6.
        assert "R318-4" in result["result"]
        assert "R3180-1" in result["result"]
        assert "R318-1" not in result["result"]
        assert "Articles 4-6 sur 8" in result["result"]
        assert "Page 2 affichée" in result["message"]

    async def test_page_beyond_range_returns_hint(self):
        with patch(self.TOOL) as mock_code_cls:
            _patch_code(mock_code_cls)
            result = await lister_articles(code_name="Code de la route", page=10)
        assert result["status"] == "success"
        assert result["result"] == "Aucun résultat."
        assert "hors limites" in result["message"]

    async def test_unknown_prefix_suggests_listing_without_prefix(self):
        with patch(self.TOOL) as mock_code_cls:
            _patch_code(mock_code_cls)
            result = await lister_articles(code_name="Code de la route", section="Z999")
        assert result["status"] == "success"
        assert result["result"] == "Aucun résultat."
        assert "sans préfixe" in result["message"]
        # Default include_abrogated=False: the hint must also offer the
        # abrogated retry before the caller assumes the prefix is a typo.
        assert "include_abrogated=true" in result["message"]

    async def test_empty_code_returns_no_results(self):
        empty = CodeModel(title="Code test", sections=[], articles=None)
        with patch(self.TOOL) as mock_code_cls:
            _patch_code(mock_code_cls, code_model=empty)
            result = await lister_articles(code_name="Code de la route")
        assert result["status"] == "success"
        assert result["result"] == "Aucun résultat."
        assert "Aucun article trouvé." in result["message"]

    async def test_resolution_failure_is_reported_as_error(self):
        with patch(self.TOOL) as mock_code_cls:
            mock_code_cls.return_value._resolve_code_cid.side_effect = ValueError(
                "Code juridique introuvable: Code de la route"
            )
            result = await lister_articles(code_name="Code de la route")
        assert result["status"] == "error"
        assert "introuvable" in result["error"]

    async def test_invalid_page_is_rejected(self):
        with patch(self.TOOL) as mock_code_cls:
            _patch_code(mock_code_cls)
            result = await lister_articles(code_name="Code de la route", page=0)
        assert result["status"] == "error"
        assert "page invalide" in result["error"]

    async def test_code_name_is_accent_tolerant(self):
        with patch(self.TOOL) as mock_code_cls:
            _patch_code(mock_code_cls)
            result = await lister_articles(code_name="code de la route")
        assert result["status"] == "success"
        mock_code_cls.return_value._resolve_code_cid.assert_called_once_with(
            "Code de la route"
        )

    async def test_include_abrogated_is_forwarded_to_the_fetcher(self):
        with patch(self.TOOL) as mock_code_cls:
            fetcher = _patch_code(mock_code_cls)
            await lister_articles(code_name="Code de la route", include_abrogated=True)
        fetcher.include_abrogated.assert_called_once_with(True)

    async def test_include_abrogated_defaults_to_false(self):
        with patch(self.TOOL) as mock_code_cls:
            fetcher = _patch_code(mock_code_cls)
            await lister_articles(code_name="Code de la route")
        fetcher.include_abrogated.assert_called_once_with(False)

    async def test_fetch_receives_resolved_cid_and_today(self):
        with patch(self.TOOL) as mock_code_cls:
            fetcher = _patch_code(mock_code_cls)
            await lister_articles(code_name="Code de la route")
        mock_code_cls.return_value.fetch_code.assert_called_once_with(
            "LEGITEXT000006074228"
        )
        (date_arg,) = fetcher.include_abrogated.return_value.at.call_args.args
        assert re.fullmatch(r"\d{4}-\d{2}-\d{2}", date_arg)

    async def test_section_prefix_tolerates_dots_and_spaces(self):
        """ "R. 318" must match the same R318-* numbers as "R318"."""
        with patch(self.TOOL) as mock_code_cls:
            _patch_code(mock_code_cls)
            result = await lister_articles(
                code_name="Code de la route", section="R. 318"
            )
        assert result["status"] == "success"
        assert "R318-1" in result["result"]
        assert "R3180-1" not in result["result"]
        assert "sur 5" in result["result"]

    async def test_truncated_output_is_reported_in_message(self):
        with (
            patch(self.TOOL) as mock_code_cls,
            patch(
                "legifrance_mcp.src.tools.lister_articles_tool.MAX_CHARS_SINGLE_DOCUMENT",
                50,
            ),
        ):
            _patch_code(mock_code_cls)
            result = await lister_articles(code_name="Code de la route")
        assert result["status"] == "success"
        assert "tronqué" in result["message"]
        assert "contenu tronqué" in result["result"]


class TestRechercherDansPlusieursCodes:
    TOOL = "legifrance_mcp.src.tools.rechercher_dans_plusieurs_codes_tool.Code"

    @staticmethod
    def _article(number="L110-1", title="Objet", url="https://example.org/1"):
        return MagicMock(number=number, title=title, url=url)

    @staticmethod
    def _chain(mock_code_cls, vigueur: bool = True):
        """Returns the .text builder where the per-code query chain starts."""
        with_formatter = mock_code_cls.return_value.search.return_value.in_code.return_value.with_formatter.return_value
        if vigueur:
            return with_formatter.with_legal_status.return_value.text
        return with_formatter.text

    async def test_empty_search_returns_error(self):
        result = await rechercher_dans_plusieurs_codes(search="   ")
        assert result["status"] == "error"
        assert "requis" in result["error"]

    async def test_unknown_code_names_are_all_listed_in_the_error(self):
        result = await rechercher_dans_plusieurs_codes(
            search="x", code_names=["Code civil", "Pas un code", "Aussi pas un code"]
        )
        assert result["status"] == "error"
        assert "Pas un code" in result["error"]
        assert "Aussi pas un code" in result["error"]
        assert "Code civil" not in result["error"]

    async def test_default_sweep_covers_the_ten_major_codes(self):
        with patch(self.TOOL) as mock_code_cls:
            text = self._chain(mock_code_cls)
            text.return_value.execute.return_value = []
            result = await rechercher_dans_plusieurs_codes(search="moteur")
        in_code = mock_code_cls.return_value.search.return_value.in_code
        assert in_code.call_count == len(DEFAULT_CODE_NAMES)
        # Not just the count: each default name must reach the builder as
        # its resolved NomCode, in order.
        assert [c.args[0] for c in in_code.call_args_list] == [
            resolve_code_name(name) for name in DEFAULT_CODE_NAMES
        ]
        assert result["status"] == "success"

    async def test_default_sweep_groups_non_empty_results(self):
        with patch(self.TOOL) as mock_code_cls:
            text = self._chain(mock_code_cls)
            text.return_value.execute.side_effect = [
                [self._article(number="L110-1", title="Objet du code")],
                *([[]] * (len(DEFAULT_CODE_NAMES) - 1)),
            ]
            result = await rechercher_dans_plusieurs_codes(search="moteur")
        assert result["status"] == "success"
        assert "## Code civil — 1 résultat(s)" in result["result"]
        assert "L110-1" in result["result"]
        assert (
            "1 code(s) avec des résultats sur 10 code(s) recherché(s)"
            in result["result"]
        )
        assert "1 article(s) trouvé(s) dans 1 code(s) sur 10." in result["message"]

    async def test_results_are_grouped_per_code(self):
        with patch(self.TOOL) as mock_code_cls:
            text = self._chain(mock_code_cls)
            text.return_value.execute.side_effect = [
                [self._article(number="L110-1", title="Objet du code")],
                [self._article(number="R318-1", title="Coupure du moteur")],
            ]
            result = await rechercher_dans_plusieurs_codes(
                search="moteur",
                code_names=["Code des transports", "Code de la route"],
            )
        assert result["status"] == "success"
        assert "## Code des transports — 1 résultat(s)" in result["result"]
        assert "## Code de la route — 1 résultat(s)" in result["result"]
        assert "L110-1" in result["result"]
        assert "R318-1" in result["result"]
        assert (
            "2 code(s) avec des résultats sur 2 code(s) recherché(s)"
            in result["result"]
        )
        assert "2 article(s) au total" in result["result"]
        assert "2 article(s) trouvé(s) dans 2 code(s) sur 2." in result["message"]

    async def test_duplicate_code_names_are_deduplicated(self):
        with patch(self.TOOL) as mock_code_cls:
            text = self._chain(mock_code_cls)
            text.return_value.execute.return_value = []
            await rechercher_dans_plusieurs_codes(
                search="x", code_names=["Code de la route", "code de la route"]
            )
        in_code = mock_code_cls.return_value.search.return_value.in_code
        assert in_code.call_count == 1
        assert in_code.call_args.args[0] == NomCode.CDLR

    async def test_one_failing_code_does_not_discard_the_other_results(self):
        with patch(self.TOOL) as mock_code_cls:
            text = self._chain(mock_code_cls)
            text.return_value.execute.side_effect = [
                RuntimeError("API indisponible"),
                [self._article(number="P211-1", title="Coupure du moteur")],
                *([[]] * (len(DEFAULT_CODE_NAMES) - 2)),
            ]
            result = await rechercher_dans_plusieurs_codes(search="moteur")
        assert result["status"] == "success"
        assert "## Code pénal — 1 résultat(s)" in result["result"]
        assert "P211-1" in result["result"]
        assert "Codes non interrogés (erreur): Code civil" in result["result"]
        assert "1 article(s) trouvé(s) dans 1 code(s) sur 9." in result["message"]
        assert "1 code(s) non interrogé(s)" in result["message"]

    async def test_all_codes_failing_returns_an_error(self):
        with patch(self.TOOL) as mock_code_cls:
            text = self._chain(mock_code_cls)
            text.return_value.execute.side_effect = RuntimeError("API indisponible")
            result = await rechercher_dans_plusieurs_codes(
                search="moteur", code_names=["Code civil"]
            )
        assert result["status"] == "error"
        assert "Échec de la recherche" in result["error"]
        assert "API indisponible" in result["message"]

    async def test_partial_failure_with_empty_hits_reports_failed_codes(self):
        with patch(self.TOOL) as mock_code_cls:
            text = self._chain(mock_code_cls)
            text.return_value.execute.side_effect = [
                RuntimeError("API indisponible"),
                *([[]] * (len(DEFAULT_CODE_NAMES) - 1)),
            ]
            result = await rechercher_dans_plusieurs_codes(search="moteur")
        assert result["status"] == "success"
        assert result["result"] == "Aucun résultat."
        assert "9 code(s) interrogé(s)" in result["message"]
        assert "la recherche a échoué sur Code civil" in result["message"]

    async def test_vigueur_filter_is_applied_by_default(self):
        with patch(self.TOOL) as mock_code_cls:
            with_formatter = mock_code_cls.return_value.search.return_value.in_code.return_value.with_formatter.return_value
            builder = with_formatter.with_legal_status.return_value
            builder.text.return_value.execute.return_value = []
            await rechercher_dans_plusieurs_codes(search="x", code_names=["Code civil"])
        with_formatter.with_legal_status.assert_called_once()
        (statuses,) = with_formatter.with_legal_status.call_args.args
        assert [s.value for s in statuses] == ["VIGUEUR"]

    async def test_uniquement_en_vigueur_false_skips_the_filter(self):
        with patch(self.TOOL) as mock_code_cls:
            builder = mock_code_cls.return_value.search.return_value.in_code.return_value.with_formatter.return_value
            builder.text.return_value.paginate.return_value.execute.return_value = []
            await rechercher_dans_plusieurs_codes(
                search="x", uniquement_en_vigueur=False
            )
        builder.with_legal_status.assert_not_called()
        builder.text.return_value.paginate.assert_called_with(
            page_number=1, page_size=MAX_HITS_PER_CODE
        )

    async def test_all_codes_empty_returns_guidance(self):
        with patch(self.TOOL) as mock_code_cls:
            text = self._chain(mock_code_cls)
            text.return_value.execute.return_value = []
            result = await rechercher_dans_plusieurs_codes(search="coupure moteur")
        assert result["status"] == "success"
        assert result["result"] == "Aucun résultat."
        assert "Pistes pour relancer" in result["message"]
        assert "Aucun article trouvé dans 10 code(s) recherché(s)" in result["message"]
        assert "rechercher_dans_texte_legal" in result["message"]
        assert "arrêtés" in result["message"]

    async def test_search_is_stripped_and_sweeps_all_fields(self):
        with patch(self.TOOL) as mock_code_cls:
            text = self._chain(mock_code_cls)
            text.return_value.execute.return_value = []
            await rechercher_dans_plusieurs_codes(search="  bail  ")
        assert text.call_args.args[0] == "bail"
        assert text.call_args.kwargs["in_field"] == TypeChampCode.ALL

    async def test_vigueur_results_are_sliced_without_paginating(self):
        # Review finding: with_legal_status + paginate capped pylegifrance's
        # pre-filter extraction at page_size, so abrogated extracts could
        # consume all slots and post-filter to zero; the vigueur branch now
        # executes unpaginated and slices afterwards.
        articles = [self._article(number=f"L{i}") for i in range(8)]
        with patch(self.TOOL) as mock_code_cls:
            text = self._chain(mock_code_cls)
            text.return_value.execute.return_value = articles
            result = await rechercher_dans_plusieurs_codes(
                search="x", code_names=["Code civil"]
            )
        assert "## Code civil — 5 résultat(s)" in result["result"]
        text.return_value.paginate.assert_not_called()

    async def test_long_titles_are_truncated(self):
        long_title = "T" * 300
        with patch(self.TOOL) as mock_code_cls:
            text = self._chain(mock_code_cls)
            text.return_value.execute.return_value = [self._article(title=long_title)]
            result = await rechercher_dans_plusieurs_codes(
                search="x", code_names=["Code civil"]
            )
        assert long_title not in result["result"]
        assert "…" in result["result"]

    async def test_unexpected_exception_returns_error_dict(self):
        with patch(self.TOOL, side_effect=RuntimeError("boom")):
            result = await rechercher_dans_plusieurs_codes(search="x")
        assert result["status"] == "error"
        assert "boom" in result["error"]

    async def test_empty_code_names_returns_error(self):
        # Review finding: code_names=[] used to "succeed" having swept zero
        # codes; it must be rejected like any other invalid input.
        result = await rechercher_dans_plusieurs_codes(search="x", code_names=[])
        assert result["status"] == "error"
        assert "Aucun code juridique à interroger" in result["error"]

    async def test_code_names_over_the_cap_are_rejected(self):
        # Review finding: unbounded code_names meant 70+ API calls and an
        # oversized response; explicit lists are capped per pass.
        names = [f"Code inconnu {i}" for i in range(MAX_CODES_PER_SWEEP + 1)]
        result = await rechercher_dans_plusieurs_codes(search="x", code_names=names)
        assert result["status"] == "error"
        assert "dépasse la limite de 20" in result["error"]

    async def test_consecutive_failures_abort_the_sweep(self):
        # Review finding: lazy OAuth + the per-request retry layer can
        # multiply one dead API into many calls; after MAX_CONSECUTIVE-
        # FAILURES consecutive per-code failures the sweep stops and the
        # remaining codes are reported as unqueried, not attempted.
        with patch(self.TOOL) as mock_code_cls:
            text = self._chain(mock_code_cls)
            text.return_value.execute.side_effect = [
                [self._article(number="L110-1", title="Objet du code")],
                RuntimeError("API indisponible"),
                RuntimeError("API indisponible"),
                [self._article(number="L2")],
            ]
            result = await rechercher_dans_plusieurs_codes(
                search="moteur",
                code_names=[
                    "Code civil",
                    "Code pénal",
                    "Code du travail",
                    "Code de commerce",
                ],
            )
        assert result["status"] == "success"
        assert "## Code civil — 1 résultat(s)" in result["result"]
        assert (
            "Codes non interrogés (erreur): Code pénal, Code du travail, "
            "Code de commerce"
        ) in result["result"]
        assert text.return_value.execute.call_count == 3
        assert "1 article(s) trouvé(s) dans 1 code(s) sur 1." in result["message"]

    async def test_oversized_sweep_output_is_truncated(self):
        # Review finding: the grouped output was never truncated; a full
        # 20-code sweep exceeds the single-document budget.
        articles = [
            self._article(
                number=f"L{i}",
                title="T" * 120,
                url="https://example.org/" + "u" * 90,
            )
            for i in range(MAX_HITS_PER_CODE)
        ]
        names = [member.value for member in list(NomCode)[:MAX_CODES_PER_SWEEP]]
        with patch(self.TOOL) as mock_code_cls:
            text = self._chain(mock_code_cls)
            text.return_value.execute.return_value = articles
            result = await rechercher_dans_plusieurs_codes(search="x", code_names=names)
        assert result["result"].startswith("## ")
        assert "contenu tronqué" in result["result"]


class TestRechercherTexteLegal:
    async def test_no_results_returns_explicit_message(self):
        with patch(
            "legifrance_mcp.src.tools.rechercher_texte_legal_tool.Loda"
        ) as mock_loda_cls:
            mock_loda_cls.return_value.search.return_value = []
            result = await rechercher_dans_texte_legal(search="zzzzz")
        assert result["result"] == "Aucun résultat."

    async def test_empty_result_returns_actionable_guidance(self):
        """Issue #86: retry hints and sibling tools instead of a dead end."""
        with patch(
            "legifrance_mcp.src.tools.rechercher_texte_legal_tool.Loda"
        ) as mock_loda_cls:
            mock_loda_cls.return_value.search.return_value = []
            result = await rechercher_dans_texte_legal(search="zzzzz")
        assert "Pistes pour relancer" in result["message"]
        assert "rechercher_code" in result["message"]

    async def test_blank_text_id_returns_error(self):
        """Empty/whitespace text_id is rejected before hitting the API."""
        result = await rechercher_dans_texte_legal(text_id="   ")
        assert result["status"] == "error"
        assert "text_id" in result["error"]

    async def test_text_id_only_empty_result_has_no_term_hints(self):
        """A text_id-only lookup has no terms to broaden -- no retry hints,
        but the sibling redirects still apply."""
        with patch(
            "legifrance_mcp.src.tools.rechercher_texte_legal_tool.Loda"
        ) as mock_loda_cls:
            mock_loda_cls.return_value.search.return_value = []
            result = await rechercher_dans_texte_legal(text_id="78-17")
        assert "Élargir les termes" not in result["message"]
        assert "rechercher_code" in result["message"]

    async def test_champ_hint_advises_omission_not_switching_to_all(self):
        """An explicit champ/type_recherche/proximity makes pylegifrance emit
        a single targeted field; the widest retry is dropping the restriction
        (ALL+TEXTE+TITLE combined), so the hint must not suggest champ="ALL"
        -- even when ALL is already the requested field."""
        with patch(
            "legifrance_mcp.src.tools.rechercher_texte_legal_tool.Loda"
        ) as mock_loda_cls:
            mock_loda_cls.return_value.search.return_value = []
            result = await rechercher_dans_texte_legal(search="zzzzz", champ="ALL")
        assert "Retirer le paramètre champ" in result["message"]
        assert 'champ="ALL"' not in result["message"]

    async def test_num_article_search_has_no_term_variants(self):
        with patch(
            "legifrance_mcp.src.tools.rechercher_texte_legal_tool.Loda"
        ) as mock_loda_cls:
            mock_loda_cls.return_value.search.return_value = []
            result = await rechercher_dans_texte_legal(
                search="L 1240", champ="NUM_ARTICLE"
            )
        assert "Essayer d'autres formulations" not in result["message"]

    async def test_returns_formatted_texts_on_success(self):
        texte = MagicMock()
        texte.to_markdown.return_value = "## Loi 78-17\n\ncontenu"
        with patch(
            "legifrance_mcp.src.tools.rechercher_texte_legal_tool.Loda"
        ) as mock_loda_cls:
            mock_loda_cls.return_value.search.return_value = [texte]
            result = await rechercher_dans_texte_legal(
                search="informatique", type_recherche="EXPRESSION_EXACTE", page_size=500
            )
        assert "Loi 78-17" in result["result"]

    async def test_normalizes_type_recherche_before_building_query(self):
        with patch(
            "legifrance_mcp.src.tools.rechercher_texte_legal_tool.Loda"
        ) as mock_loda_cls:
            mock_loda_cls.return_value.search.return_value = []
            await rechercher_dans_texte_legal(
                search="x", type_recherche="EXPRESSION_EXACTE"
            )

        query = mock_loda_cls.return_value.search.call_args.args[0]
        assert query.type_recherche.value == "EXACTE"

    async def test_proximite_is_forwarded_as_proximity(self):
        with patch(
            "legifrance_mcp.src.tools.rechercher_texte_legal_tool.Loda"
        ) as mock_loda_cls:
            mock_loda_cls.return_value.search.return_value = []
            await rechercher_dans_texte_legal(search="dommages intérêts", proximite=3)

        query = mock_loda_cls.return_value.search.call_args.args[0]
        assert query.proximity == 3

    async def test_unexpected_exception_returns_error_dict(self):
        with patch(
            "legifrance_mcp.src.tools.rechercher_texte_legal_tool.Loda",
            side_effect=RuntimeError("boom"),
        ):
            result = await rechercher_dans_texte_legal(search="x")
        assert result["status"] == "error"
        assert "boom" in result["error"]

    async def test_text_id_and_champ_are_forwarded(self):
        with patch(
            "legifrance_mcp.src.tools.rechercher_texte_legal_tool.Loda"
        ) as mock_loda_cls:
            mock_loda_cls.return_value.search.return_value = []
            await rechercher_dans_texte_legal(
                text_id="78-17", search="7", champ="NUM_ARTICLE"
            )

        query = mock_loda_cls.return_value.search.call_args.args[0]
        assert query.text_id == "78-17"
        assert query.champ.value == "NUM_ARTICLE"

    async def test_champ_is_folded_case_insensitively(self):
        """Issue #49: "num_article" resolves to the canonical NUM_ARTICLE
        value instead of being rejected by a case-sensitive allowlist."""
        with patch(
            "legifrance_mcp.src.tools.rechercher_texte_legal_tool.Loda"
        ) as mock_loda_cls:
            mock_loda_cls.return_value.search.return_value = []
            await rechercher_dans_texte_legal(search="x", champ="num_article")

        query = mock_loda_cls.return_value.search.call_args.args[0]
        assert query.champ.value == "NUM_ARTICLE"

    async def test_default_page_size_is_max_page_size(self):
        """Issue #47: le modèle Loda (page_size=10 par défaut, page unique)
        tronquait silencieusement au-delà de 10 résultats; une recherche
        simple demande désormais la pleine page, comme les outils JURI."""
        with patch(
            "legifrance_mcp.src.tools.rechercher_texte_legal_tool.Loda"
        ) as mock_loda_cls:
            mock_loda_cls.return_value.search.return_value = []
            await rechercher_dans_texte_legal(search="x")

        query = mock_loda_cls.return_value.search.call_args.args[0]
        assert query.page_size == 20


class TestRechercherJurisprudenceJudiciaire:
    async def test_no_results_returns_explicit_message(self):
        with patch("legifrance_mcp.src.legifrance_client.JuriAPI") as mock_juri_cls:
            mock_juri_cls.return_value.search.return_value = []
            result = await rechercher_jurisprudence_judiciaire(search="zzzzz")
        assert result["result"] == "Aucun résultat."

    async def test_empty_result_redirects_to_the_administrative_base(self):
        """Issue #86: the JURI dead end points at CETAT and judilibre."""
        with patch("legifrance_mcp.src.legifrance_client.JuriAPI") as mock_juri_cls:
            mock_juri_cls.return_value.search.return_value = []
            result = await rechercher_jurisprudence_judiciaire(search="zzzzz")
        assert "rechercher_jurisprudence_administrative" in result["message"]
        assert "rechercher_jurisprudence_judilibre" in result["message"]

    async def test_champ_hint_omitted_when_field_is_already_all(self):
        """JuriSearchRequest defaults field to ALL with no broadening
        fallback, so an explicit champ="ALL" is already the widest option
        and suggesting to remove it would be noise."""
        with patch("legifrance_mcp.src.legifrance_client.JuriAPI") as mock_juri_cls:
            mock_juri_cls.return_value.search.return_value = []
            result = await rechercher_jurisprudence_judiciaire(
                search="zzzzz", champ="ALL"
            )
        assert "Retirer le filtre champ" not in result["message"]

    async def test_champ_hint_shown_for_narrow_field(self):
        with patch("legifrance_mcp.src.legifrance_client.JuriAPI") as mock_juri_cls:
            mock_juri_cls.return_value.search.return_value = []
            result = await rechercher_jurisprudence_judiciaire(
                search="zzzzz", champ="TITLE"
            )
        assert "Retirer le filtre champ" in result["message"]

    async def test_returns_formatted_decisions_on_success(self):
        decision = MagicMock()
        decision.to_markdown.return_value = "## Cour de cassation\n\nRésumé"
        with patch("legifrance_mcp.src.legifrance_client.JuriAPI") as mock_juri_cls:
            mock_juri_cls.return_value.search.return_value = [decision]
            result = await rechercher_jurisprudence_judiciaire(
                search="licenciement",
                type_recherche="AU_MOINS_UN_MOT",
                page_size=500,
                champ="ALL",
                sort="DATE_DESC",
                publication_bulletin=["T"],
                largest_page=True,
                juri_keys=["titre"],
                juridiction_judiciaire=["Cour de cassation"],
            )
        assert "Cour de cassation" in result["result"]

    async def test_largest_page_uses_max_page_size(self):
        with patch("legifrance_mcp.src.legifrance_client.JuriAPI") as mock_juri_cls:
            mock_juri_cls.return_value.search.return_value = []
            await rechercher_jurisprudence_judiciaire(search="x", largest_page=True)

        query = mock_juri_cls.return_value.search.call_args.args[0]
        assert query.page_size == 20

    async def test_default_page_size_is_max_page_size(self):
        """Issue #47: the JURI model default (5) silently truncated the
        first page; a plain search now requests the largest page."""
        with patch("legifrance_mcp.src.legifrance_client.JuriAPI") as mock_juri_cls:
            mock_juri_cls.return_value.search.return_value = []
            await rechercher_jurisprudence_judiciaire(search="x")

        query = mock_juri_cls.return_value.search.call_args.args[0]
        assert query.page_size == 20

    async def test_default_search_notes_other_pages_exist(self):
        """Issue #47: with the default page size, >10 results now carry the
        hidden-results page hint (previously unreachable)."""
        decision = MagicMock()
        decision.to_markdown.return_value = "## Décision\n\nRésumé"
        with patch("legifrance_mcp.src.legifrance_client.JuriAPI") as mock_juri_cls:
            mock_juri_cls.return_value.search.return_value = [decision] * 12
            result = await rechercher_jurisprudence_judiciaire(search="x")
        assert "12 résultat" in result["message"]
        assert "page 1 affichée" in result["result"]
        assert "d'autres pages peuvent exister" in result["result"]

    async def test_invalid_sort_is_rejected_with_valid_values(self):
        """Issue #50: no raw pydantic error -- actionable rejection."""
        with patch("legifrance_mcp.src.legifrance_client.JuriAPI") as mock_juri_cls:
            result = await rechercher_jurisprudence_judiciaire(
                search="x", sort="BOGUS_SORT"
            )
        assert result["status"] == "error"
        assert "BOGUS_SORT" in result["error"]
        assert "PERTINENCE" in result["message"]
        mock_juri_cls.return_value.search.assert_not_called()

    async def test_invalid_champ_is_rejected_with_valid_values(self):
        with patch("legifrance_mcp.src.legifrance_client.JuriAPI") as mock_juri_cls:
            result = await rechercher_jurisprudence_judiciaire(
                search="x", champ="BOGUS_CHAMP"
            )
        assert result["status"] == "error"
        assert "BOGUS_CHAMP" in result["error"]
        assert "NUM_ARTICLE" in result["message"]
        mock_juri_cls.return_value.search.assert_not_called()

    async def test_sort_and_champ_are_folded_to_canonical_values(self):
        """Issues #49/#50: case/accent-insensitive matching, like code_name."""
        with patch("legifrance_mcp.src.legifrance_client.JuriAPI") as mock_juri_cls:
            mock_juri_cls.return_value.search.return_value = []
            await rechercher_jurisprudence_judiciaire(
                search="x", sort="date_desc", champ="num_affaire"
            )
        query = mock_juri_cls.return_value.search.call_args.args[0]
        assert query.sort.value == "DATE_DESC"
        assert query.field.value == "NUM_AFFAIRE"

    async def test_proximite_is_forwarded_as_proximity(self):
        with patch("legifrance_mcp.src.legifrance_client.JuriAPI") as mock_juri_cls:
            mock_juri_cls.return_value.search.return_value = []
            await rechercher_jurisprudence_judiciaire(
                search="dommages intérêts", proximite=3
            )

        query = mock_juri_cls.return_value.search.call_args.args[0]
        assert query.proximity == 3

    async def test_unexpected_exception_returns_error_dict(self):
        with patch(
            "legifrance_mcp.src.legifrance_client.JuriAPI",
            side_effect=RuntimeError("boom"),
        ):
            result = await rechercher_jurisprudence_judiciaire(search="x")
        assert result["status"] == "error"
        assert "boom" in result["error"]

    async def test_page_size_is_clamped_without_largest_page(self):
        with patch("legifrance_mcp.src.legifrance_client.JuriAPI") as mock_juri_cls:
            mock_juri_cls.return_value.search.return_value = []
            await rechercher_jurisprudence_judiciaire(search="x", page_size=500)

        query = mock_juri_cls.return_value.search.call_args.args[0]
        assert query.page_size == 20


class TestRechercherJurisprudenceAdministrative:
    async def test_no_results_returns_explicit_message(self):
        with patch("legifrance_mcp.src.legifrance_client.JuriAPI") as mock_juri_cls:
            mock_juri_cls.return_value.search.return_value = []
            result = await rechercher_jurisprudence_administrative(search="zzzzz")
        assert result["result"] == "Aucun résultat."

    async def test_empty_result_redirects_to_the_judicial_base(self):
        """Issue #86: the CETAT dead end points back at JURI."""
        with patch("legifrance_mcp.src.legifrance_client.JuriAPI") as mock_juri_cls:
            mock_juri_cls.return_value.search.return_value = []
            result = await rechercher_jurisprudence_administrative(search="zzzzz")
        assert "rechercher_jurisprudence_judiciaire" in result["message"]

    async def test_returns_formatted_decisions_on_success(self):
        decision = MagicMock()
        decision.to_markdown.return_value = "## Conseil d'État\n\nRésumé"
        with patch("legifrance_mcp.src.legifrance_client.JuriAPI") as mock_juri_cls:
            mock_juri_cls.return_value.search.return_value = [decision]
            result = await rechercher_jurisprudence_administrative(
                search="territorialité fiscale",
                type_recherche="AU_MOINS_UN_MOT",
                page_size=500,
                champ="ALL",
                sort="DATE_DESC",
                largest_page=True,
                juri_keys=["titre"],
            )
        assert "Conseil d'État" in result["result"]

    async def test_searches_the_cetat_fond(self):
        with patch("legifrance_mcp.src.legifrance_client.JuriAPI") as mock_juri_cls:
            mock_juri_cls.return_value.search.return_value = []
            await rechercher_jurisprudence_administrative(search="x")

        query = mock_juri_cls.return_value.search.call_args.args[0]
        assert query.fond == "CETAT"

    async def test_largest_page_uses_max_page_size(self):
        with patch("legifrance_mcp.src.legifrance_client.JuriAPI") as mock_juri_cls:
            mock_juri_cls.return_value.search.return_value = []
            await rechercher_jurisprudence_administrative(search="x", largest_page=True)

        query = mock_juri_cls.return_value.search.call_args.args[0]
        assert query.page_size == 20

    async def test_proximite_is_forwarded_as_proximity(self):
        with patch("legifrance_mcp.src.legifrance_client.JuriAPI") as mock_juri_cls:
            mock_juri_cls.return_value.search.return_value = []
            await rechercher_jurisprudence_administrative(
                search="dommages intérêts", proximite=3
            )

        query = mock_juri_cls.return_value.search.call_args.args[0]
        assert query.proximity == 3

    async def test_unexpected_exception_returns_error_dict(self):
        with patch(
            "legifrance_mcp.src.legifrance_client.JuriAPI",
            side_effect=RuntimeError("boom"),
        ):
            result = await rechercher_jurisprudence_administrative(search="x")
        assert result["status"] == "error"
        assert "boom" in result["error"]

    async def test_page_size_is_clamped_without_largest_page(self):
        with patch("legifrance_mcp.src.legifrance_client.JuriAPI") as mock_juri_cls:
            mock_juri_cls.return_value.search.return_value = []
            await rechercher_jurisprudence_administrative(search="x", page_size=500)

        query = mock_juri_cls.return_value.search.call_args.args[0]
        assert query.page_size == 20


class TestRechercherJudilibre:
    async def test_missing_key_id_returns_clear_error(self):
        with patch(
            "legifrance_mcp.src.tools.rechercher_judilibre_tool.get_judilibre_client",
            side_effect=ValueError("JUDILIBRE_API_KEY doit être défini"),
        ):
            result = await rechercher_jurisprudence_judilibre(search="licenciement")
        assert result["status"] == "error"
        assert "JUDILIBRE_API_KEY" in result["error"]

    async def test_no_results_returns_explicit_message(self):
        with (
            patch(
                "legifrance_mcp.src.tools.rechercher_judilibre_tool.get_judilibre_client"
            ),
            patch(
                "legifrance_mcp.src.tools.rechercher_judilibre_tool.JudilibreAPI"
            ) as mock_judilibre_cls,
        ):
            mock_judilibre_cls.return_value.search.return_value = []
            result = await rechercher_jurisprudence_judilibre(search="zzzzz")
        assert result["result"] == "Aucun résultat."

    async def test_empty_result_returns_actionable_guidance(self):
        """Issue #86: the Judilibre dead end points at the two Légifrance
        case-law bases."""
        with (
            patch(
                "legifrance_mcp.src.tools.rechercher_judilibre_tool.get_judilibre_client"
            ),
            patch(
                "legifrance_mcp.src.tools.rechercher_judilibre_tool.JudilibreAPI"
            ) as mock_judilibre_cls,
        ):
            mock_judilibre_cls.return_value.search.return_value = []
            result = await rechercher_jurisprudence_judilibre(search="licenciement")
        assert "Pistes pour relancer" in result["message"]
        assert "rechercher_jurisprudence_judiciaire" in result["message"]
        assert "rechercher_jurisprudence_administrative" in result["message"]

    async def test_empty_result_mentions_widening_dates_when_dates_given(self):
        with (
            patch(
                "legifrance_mcp.src.tools.rechercher_judilibre_tool.get_judilibre_client"
            ),
            patch(
                "legifrance_mcp.src.tools.rechercher_judilibre_tool.JudilibreAPI"
            ) as mock_judilibre_cls,
        ):
            mock_judilibre_cls.return_value.search.return_value = []
            result = await rechercher_jurisprudence_judilibre(
                search="licenciement",
                date_start="2020-01-01",
                date_end="2024-01-01",
            )
        assert "plage de dates" in result["message"]

    async def test_returns_formatted_decisions_on_success(self):
        decision = MagicMock()
        decision.to_markdown.return_value = "## Cour de cassation\n\nRésumé"
        with (
            patch(
                "legifrance_mcp.src.tools.rechercher_judilibre_tool.get_judilibre_client"
            ),
            patch(
                "legifrance_mcp.src.tools.rechercher_judilibre_tool.JudilibreAPI"
            ) as mock_judilibre_cls,
        ):
            mock_judilibre_cls.return_value.search.return_value = [decision]
            result = await rechercher_jurisprudence_judilibre(
                search="licenciement sans cause réelle et sérieuse"
            )
        assert "Cour de cassation" in result["result"]

    async def test_optional_filters_are_forwarded(self):
        with (
            patch(
                "legifrance_mcp.src.tools.rechercher_judilibre_tool.get_judilibre_client"
            ),
            patch(
                "legifrance_mcp.src.tools.rechercher_judilibre_tool.JudilibreAPI"
            ) as mock_judilibre_cls,
        ):
            mock_judilibre_cls.return_value.search.return_value = []
            await rechercher_jurisprudence_judilibre(
                search="x",
                jurisdiction=["Cour de cassation"],
                chamber=["Chambre sociale"],
                date_start="2020-01-01",
                date_end="2020-12-31",
                page_size=5,
            )
        kwargs = mock_judilibre_cls.return_value.search.call_args.kwargs
        assert kwargs["jurisdiction"] == ["Cour de cassation"]
        assert kwargs["chamber"] == ["Chambre sociale"]
        assert kwargs["date_start"] == "2020-01-01"
        assert kwargs["date_end"] == "2020-12-31"
        assert kwargs["page_size"] == 5

    async def test_unexpected_exception_returns_error_dict(self):
        with (
            patch(
                "legifrance_mcp.src.tools.rechercher_judilibre_tool.get_judilibre_client"
            ),
            patch(
                "legifrance_mcp.src.tools.rechercher_judilibre_tool.JudilibreAPI",
                side_effect=RuntimeError("boom"),
            ),
        ):
            result = await rechercher_jurisprudence_judilibre(search="x")
        assert result["status"] == "error"
        assert "boom" in result["error"]


class TestGetTextHistory:
    async def test_unknown_text_id_returns_explicit_message(self):
        with patch(
            "legifrance_mcp.src.tools.get_text_history_tool.Loda"
        ) as mock_loda_cls:
            mock_loda_cls.return_value.fetch.return_value = None
            mock_loda_cls.return_value.search.return_value = []
            result = await get_text_history(text_id="99-999")
        assert result["result"] == "Aucun résultat."

    async def test_resolves_law_number_via_search_before_fetching(self):
        resolved_texte = MagicMock()
        resolved_texte.format_modifications_report.return_value = (
            "## Loi 78-17\n\nImpact détaillé"
        )
        resolved_texte.versions.return_value = []

        match = MagicMock(id="LEGITEXT000006069095")

        def fake_fetch(text_id):
            if text_id == "LEGITEXT000006069095":
                return resolved_texte
            return None

        with patch(
            "legifrance_mcp.src.tools.get_text_history_tool.Loda"
        ) as mock_loda_cls:
            mock_loda_cls.return_value.fetch.side_effect = fake_fetch
            mock_loda_cls.return_value.search.return_value = [match]
            result = await get_text_history(text_id="78-17")

        assert "Impact détaillé" in result["result"]

    async def test_includes_version_history_section(self):
        version = MagicMock()
        version.date_debut.strftime.return_value = "01/01/2020"
        version.date_fin = None
        version.etat = "VIGUEUR"

        texte = MagicMock()
        texte.format_modifications_report.return_value = "Aucun impact disponible."
        texte.to_markdown.return_value = "## Texte\n\ncontenu"
        texte.versions.return_value = [version]

        with patch(
            "legifrance_mcp.src.tools.get_text_history_tool.Loda"
        ) as mock_loda_cls:
            mock_loda_cls.return_value.fetch.return_value = texte
            result = await get_text_history(text_id="78-17")

        assert "01/01/2020" in result["result"]
        assert "VIGUEUR" in result["result"]
        assert "historique des versions indisponible" not in result["result"]

    async def test_versions_failure_does_not_crash_the_tool(self):
        texte = MagicMock()
        texte.format_modifications_report.return_value = "Aucun impact disponible."
        texte.to_markdown.return_value = "## Loi 78-17\n\ncontenu"
        texte.versions.side_effect = Exception("API client error 403 - ...")

        with patch(
            "legifrance_mcp.src.tools.get_text_history_tool.Loda"
        ) as mock_loda_cls:
            mock_loda_cls.return_value.fetch.return_value = texte
            result = await get_text_history(text_id="78-17")

        assert "Loi 78-17" in result["result"]
        assert "historique des versions indisponible" in result["result"]

    async def test_missing_credentials_returns_error_dict(self):
        with patch(
            "legifrance_mcp.src.tools.get_text_history_tool.get_legifrance_client",
            side_effect=ValueError(
                "LEGIFRANCE_OAUTH_ID et LEGIFRANCE_OAUTH_SECRET doivent être définis"
            ),
        ):
            result = await get_text_history(text_id="78-17")
        assert result["status"] == "error"
        assert "LEGIFRANCE_OAUTH_ID" in result["error"]

    def test_resolve_loda_text_prefers_exact_id_match_after_fetch_failure(self):
        """Direct fetch fails transiently; among the search matches, the one
        whose id equals the requested id wins over the others."""
        resolved = MagicMock()
        match_exact = MagicMock(id="JORFTEXT000000845950", titre="Loi A")
        match_other = MagicMock(id="JORFTEXT999999999999", titre="Loi B")

        calls = {"n": 0}

        def fake_fetch(text_id):
            calls["n"] += 1
            if calls["n"] == 1:
                raise ValueError("transient failure")
            return resolved

        loda = MagicMock()
        loda.fetch.side_effect = fake_fetch
        loda.search.return_value = [match_other, match_exact]

        assert _resolve_loda_text(loda, "JORFTEXT000000845950") is resolved
        assert loda.fetch.call_args_list[-1].args[0] == "JORFTEXT000000845950"

    def test_resolve_loda_text_uses_unique_title_containing_number(self):
        resolved = MagicMock()
        match_number = MagicMock(
            id="LEGITEXT_AAA", titre="LOI n° 78-17 du 31 décembre 1978"
        )
        match_other = MagicMock(id="LEGITEXT_BBB", titre="Décret n° 2004-200")

        def fake_fetch(text_id):
            if text_id == "78-17":
                raise ValueError("bad format")
            return resolved

        loda = MagicMock()
        loda.fetch.side_effect = fake_fetch
        loda.search.return_value = [match_other, match_number]

        assert _resolve_loda_text(loda, "78-17") is resolved
        assert loda.fetch.call_args_list[-1].args[0] == "LEGITEXT_AAA"

    def test_resolve_loda_text_raises_ambiguous_with_candidates(self):
        loda = MagicMock()
        loda.fetch.side_effect = ValueError("bad format")
        loda.search.return_value = [
            MagicMock(id="LEGITEXT_AAA", titre="Loi A"),
            MagicMock(id="LEGITEXT_BBB", titre="Loi B"),
        ]

        with pytest.raises(AmbiguousTextError) as exc_info:
            _resolve_loda_text(loda, "78-17")
        message = str(exc_info.value)
        assert "LEGITEXT_AAA" in message
        assert "Loi A" in message
        assert "LEGITEXT_BBB" in message

    async def test_get_text_history_reports_ambiguity_as_error(self):
        with patch(
            "legifrance_mcp.src.tools.get_text_history_tool.Loda"
        ) as mock_loda_cls:
            mock_loda_cls.return_value.fetch.side_effect = ValueError("bad format")
            mock_loda_cls.return_value.search.return_value = [
                MagicMock(id="LEGITEXT_AAA", titre="Loi A"),
                MagicMock(id="LEGITEXT_BBB", titre="Loi B"),
            ]
            result = await get_text_history(text_id="78-17")
        assert result["status"] == "error"
        assert "LEGITEXT_AAA" in result["error"]
        assert "Loi B" in result["error"]

    async def test_backend_failure_is_reported_distinctly_from_no_results(self):
        with patch(
            "legifrance_mcp.src.tools.get_text_history_tool.Loda"
        ) as mock_loda_cls:
            mock_loda_cls.return_value.fetch.return_value = None
            mock_loda_cls.return_value.search.side_effect = RuntimeError(
                "503 Service Unavailable"
            )
            result = await get_text_history(text_id="78-17")

        assert result["status"] == "error"
        assert "503" in result["error"]

    def test_resolve_loda_text_propagates_when_search_raises(self):
        loda = MagicMock()
        loda.fetch.return_value = None
        loda.search.side_effect = RuntimeError("boom")

        with pytest.raises(RuntimeError, match="boom"):
            _resolve_loda_text(loda, "78-17")

    def test_resolve_loda_text_raises_when_matched_id_is_none(self):
        """Issue #55: a single match without an id is an unresolvable text,
        not "Aucun résultat" -- raise so the caller can retry with a direct
        LEGITEXT/JORFTEXT identifier."""
        loda = MagicMock()
        loda.fetch.return_value = None
        loda.search.return_value = [MagicMock(id=None)]

        with pytest.raises(ValueError, match="absent du résultat"):
            _resolve_loda_text(loda, "78-17")

    def test_resolve_loda_text_falls_through_when_first_fetch_raises(self):
        """text_id not matching the LEGITEXT/JORFTEXT shape .fetch() expects
        (e.g. "78-17") is expected to raise -- falls through to search."""
        match = MagicMock(id="LEGITEXT000006069095")
        resolved = MagicMock()

        def fake_fetch(text_id):
            if text_id == "78-17":
                raise ValueError("bad format")
            return resolved

        loda = MagicMock()
        loda.fetch.side_effect = fake_fetch
        loda.search.return_value = [match]

        assert _resolve_loda_text(loda, "78-17") is resolved

    async def test_unexpected_exception_building_the_report_returns_error_dict(self):
        texte = MagicMock()
        texte.versions.return_value = []
        texte.format_modifications_report.side_effect = RuntimeError("boom")

        with patch(
            "legifrance_mcp.src.tools.get_text_history_tool.Loda"
        ) as mock_loda_cls:
            mock_loda_cls.return_value.fetch.return_value = texte
            result = await get_text_history(text_id="78-17")
        assert result["status"] == "error"
        assert "boom" in result["error"]


class TestInputValidation:
    """Issue #25: invalid inputs are rejected with the tool's standard error
    dict (actionable message) and never reach the API layer."""

    async def test_rechercher_code_rejects_empty_search(self):
        with patch(
            "legifrance_mcp.src.tools.rechercher_code_tool.Code"
        ) as mock_code_cls:
            result = await rechercher_code(search="", code_name="Code civil")
        assert result["status"] == "error"
        assert "search" in result["error"]
        mock_code_cls.assert_not_called()

    async def test_rechercher_code_rejects_whitespace_only_search(self):
        with patch(
            "legifrance_mcp.src.tools.rechercher_code_tool.Code"
        ) as mock_code_cls:
            result = await rechercher_code(search="   ", code_name="Code civil")
        assert result["status"] == "error"
        mock_code_cls.assert_not_called()

    async def test_rechercher_code_rejects_unknown_champ(self):
        with patch(
            "legifrance_mcp.src.tools.rechercher_code_tool.Code"
        ) as mock_code_cls:
            result = await rechercher_code(
                search="x", code_name="Code civil", champ="BOGUS"
            )
        assert result["status"] == "error"
        assert "BOGUS" in result["error"]
        assert "NUM_ARTICLE" in result["message"]
        mock_code_cls.assert_not_called()

    async def test_rechercher_code_clamps_proximity(self):
        for raw, expected in ((-5, 1), (999, 100)):
            with patch(
                "legifrance_mcp.src.tools.rechercher_code_tool.Code"
            ) as mock_code_cls:
                builder = mock_code_cls.return_value.search.return_value.in_code.return_value.with_formatter.return_value.with_legal_status.return_value
                builder.text.return_value.execute.return_value = []
                await rechercher_code(search="x", code_name="Code civil", proximite=raw)
            assert builder.text.call_args.kwargs["proximity"] == expected

    def test_rechercher_code_signature_drops_dead_params(self):
        params = inspect.signature(rechercher_code).parameters
        assert "sort" not in params
        assert "type_recherche" not in params

    async def test_texte_legal_rejects_empty_search(self):
        with patch(
            "legifrance_mcp.src.tools.rechercher_texte_legal_tool.Loda"
        ) as mock_loda_cls:
            result = await rechercher_dans_texte_legal(search="", text_id="78-17")
        assert result["status"] == "error"
        assert "search" in result["error"]
        mock_loda_cls.assert_not_called()

    async def test_texte_legal_requires_search_or_text_id(self):
        with patch(
            "legifrance_mcp.src.tools.rechercher_texte_legal_tool.Loda"
        ) as mock_loda_cls:
            result = await rechercher_dans_texte_legal()
        assert result["status"] == "error"
        mock_loda_cls.assert_not_called()

    async def test_texte_legal_rejects_unknown_champ(self):
        with patch(
            "legifrance_mcp.src.tools.rechercher_texte_legal_tool.Loda"
        ) as mock_loda_cls:
            result = await rechercher_dans_texte_legal(search="x", champ="BOGUS")
        assert result["status"] == "error"
        assert "BOGUS" in result["error"]
        assert "NUM_ARTICLE" in result["message"]
        mock_loda_cls.assert_not_called()

    async def test_texte_legal_rejects_invalid_type_recherche(self):
        with patch(
            "legifrance_mcp.src.tools.rechercher_texte_legal_tool.Loda"
        ) as mock_loda_cls:
            result = await rechercher_dans_texte_legal(
                search="x", type_recherche="BOGUS"
            )
        assert result["status"] == "error"
        assert "BOGUS" in result["error"]
        assert "EXACTE" in result["error"]
        mock_loda_cls.assert_not_called()

    async def test_texte_legal_clamps_proximity(self):
        for raw, expected in ((-5, 1), (999, 100)):
            with patch(
                "legifrance_mcp.src.tools.rechercher_texte_legal_tool.Loda"
            ) as mock_loda_cls:
                mock_loda_cls.return_value.search.return_value = []
                await rechercher_dans_texte_legal(search="x", proximite=raw)
            query = mock_loda_cls.return_value.search.call_args.args[0]
            assert query.proximity == expected

    async def test_judiciaire_rejects_empty_search(self):
        with patch("legifrance_mcp.src.legifrance_client.JuriAPI") as mock_juri_cls:
            result = await rechercher_jurisprudence_judiciaire(search="  ")
        assert result["status"] == "error"
        assert "search" in result["error"]
        mock_juri_cls.assert_not_called()

    async def test_judiciaire_rejects_invalid_type_recherche(self):
        with patch("legifrance_mcp.src.legifrance_client.JuriAPI") as mock_juri_cls:
            result = await rechercher_jurisprudence_judiciaire(
                search="x", type_recherche="BOGUS"
            )
        assert result["status"] == "error"
        assert "BOGUS" in result["error"]
        mock_juri_cls.assert_not_called()

    async def test_judiciaire_clamps_proximity(self):
        for raw, expected in ((-5, 1), (999, 100)):
            with patch("legifrance_mcp.src.legifrance_client.JuriAPI") as mock_juri_cls:
                mock_juri_cls.return_value.search.return_value = []
                await rechercher_jurisprudence_judiciaire(search="x", proximite=raw)
            query = mock_juri_cls.return_value.search.call_args.args[0]
            assert query.proximity == expected

    async def test_administrative_rejects_empty_search(self):
        with patch("legifrance_mcp.src.legifrance_client.JuriAPI") as mock_juri_cls:
            result = await rechercher_jurisprudence_administrative(search="")
        assert result["status"] == "error"
        assert "search" in result["error"]
        mock_juri_cls.assert_not_called()

    async def test_administrative_rejects_invalid_type_recherche(self):
        with patch("legifrance_mcp.src.legifrance_client.JuriAPI") as mock_juri_cls:
            result = await rechercher_jurisprudence_administrative(
                search="x", type_recherche="BOGUS"
            )
        assert result["status"] == "error"
        assert "BOGUS" in result["error"]
        mock_juri_cls.assert_not_called()

    async def test_judilibre_rejects_empty_search(self):
        with (
            patch(
                "legifrance_mcp.src.tools.rechercher_judilibre_tool.get_judilibre_client"
            ),
            patch(
                "legifrance_mcp.src.tools.rechercher_judilibre_tool.JudilibreAPI"
            ) as mock_judilibre_cls,
        ):
            result = await rechercher_jurisprudence_judilibre(search="")
        assert result["status"] == "error"
        assert "search" in result["error"]
        mock_judilibre_cls.assert_not_called()

    async def test_judilibre_search_is_required(self):
        params = inspect.signature(rechercher_jurisprudence_judilibre).parameters
        assert params["search"].default is inspect.Parameter.empty

    async def test_judilibre_rejects_malformed_dates(self):
        invalid_kwargs: tuple[Dict[str, Any], ...] = (
            {"date_start": "31/01/2024"},
            {"date_start": "2024-1-1"},
            {"date_end": "2024-02-30"},
        )
        for kwargs in invalid_kwargs:
            with (
                patch(
                    "legifrance_mcp.src.tools.rechercher_judilibre_tool.get_judilibre_client"
                ),
                patch(
                    "legifrance_mcp.src.tools.rechercher_judilibre_tool.JudilibreAPI"
                ) as mock_judilibre_cls,
            ):
                result = await rechercher_jurisprudence_judilibre(search="x", **kwargs)
            assert result["status"] == "error"
            assert "YYYY-MM-DD" in result["message"]
            mock_judilibre_cls.assert_not_called()

    async def test_judilibre_rejects_inverted_or_equal_date_range(self):
        for start, end in (("2024-12-31", "2024-01-01"), ("2024-01-01", "2024-01-01")):
            with (
                patch(
                    "legifrance_mcp.src.tools.rechercher_judilibre_tool.get_judilibre_client"
                ),
                patch(
                    "legifrance_mcp.src.tools.rechercher_judilibre_tool.JudilibreAPI"
                ) as mock_judilibre_cls,
            ):
                result = await rechercher_jurisprudence_judilibre(
                    search="x", date_start=start, date_end=end
                )
            assert result["status"] == "error"
            assert "antérieur" in result["error"]
            mock_judilibre_cls.assert_not_called()


class TestPagination:
    """Issue #31: optional `page` (1-based) reaches the pylegifrance search
    request for every Légifrance-backed search tool; invalid pages are
    rejected with the standard error dict."""

    async def test_judiciaire_page_two_reaches_request(self):
        with patch("legifrance_mcp.src.legifrance_client.JuriAPI") as mock_juri_cls:
            mock_juri_cls.return_value.search.return_value = []
            await rechercher_jurisprudence_judiciaire(search="x", page=2)

        query = mock_juri_cls.return_value.search.call_args.args[0]
        assert query.page_number == 2

    async def test_administrative_page_two_reaches_request(self):
        with patch("legifrance_mcp.src.legifrance_client.JuriAPI") as mock_juri_cls:
            mock_juri_cls.return_value.search.return_value = []
            await rechercher_jurisprudence_administrative(search="x", page=2)

        query = mock_juri_cls.return_value.search.call_args.args[0]
        assert query.page_number == 2
        assert query.fond == "CETAT"

    async def test_juri_default_page_is_one(self):
        with patch("legifrance_mcp.src.legifrance_client.JuriAPI") as mock_juri_cls:
            mock_juri_cls.return_value.search.return_value = []
            await rechercher_jurisprudence_judiciaire(search="x")

        query = mock_juri_cls.return_value.search.call_args.args[0]
        assert query.page_number == 1

    async def test_texte_legal_page_two_reaches_request(self):
        with patch(
            "legifrance_mcp.src.tools.rechercher_texte_legal_tool.Loda"
        ) as mock_loda_cls:
            mock_loda_cls.return_value.search.return_value = []
            await rechercher_dans_texte_legal(search="x", page=2)

        query = mock_loda_cls.return_value.search.call_args.args[0]
        assert query.page_number == 2

    async def test_texte_legal_default_page_is_one(self):
        with patch(
            "legifrance_mcp.src.tools.rechercher_texte_legal_tool.Loda"
        ) as mock_loda_cls:
            mock_loda_cls.return_value.search.return_value = []
            await rechercher_dans_texte_legal(search="x")

        query = mock_loda_cls.return_value.search.call_args.args[0]
        assert query.page_number == 1

    async def test_rechercher_code_page_two_reaches_builder(self):
        with patch(
            "legifrance_mcp.src.tools.rechercher_code_tool.Code"
        ) as mock_code_cls:
            builder = mock_code_cls.return_value.search.return_value.in_code.return_value.with_formatter.return_value
            builder.text.return_value.paginate.return_value.execute.return_value = []
            await rechercher_code(
                search="x",
                code_name="Code civil",
                page=2,
                uniquement_en_vigueur=False,
            )

        assert builder.text.return_value.paginate.call_args.kwargs["page_number"] == 2

    async def test_rechercher_code_default_page_is_one(self):
        with patch(
            "legifrance_mcp.src.tools.rechercher_code_tool.Code"
        ) as mock_code_cls:
            builder = mock_code_cls.return_value.search.return_value.in_code.return_value.with_formatter.return_value
            builder.text.return_value.paginate.return_value.execute.return_value = []
            await rechercher_code(
                search="x", code_name="Code civil", uniquement_en_vigueur=False
            )

        # paginate() is always called for unfiltered searches (issue #47),
        # with page_number=1.
        assert builder.text.return_value.paginate.call_args.kwargs["page_number"] == 1

    async def test_rechercher_code_default_page_size_is_max(self):
        """Issue #47: le modèle Code (page_size=5 par défaut) tronquait
        silencieusement au-delà de 5 résultats; une recherche simple
        demande désormais la pleine page, comme les outils JURI."""
        with patch(
            "legifrance_mcp.src.tools.rechercher_code_tool.Code"
        ) as mock_code_cls:
            builder = mock_code_cls.return_value.search.return_value.in_code.return_value.with_formatter.return_value
            builder.text.return_value.paginate.return_value.execute.return_value = []
            await rechercher_code(
                search="x", code_name="Code civil", uniquement_en_vigueur=False
            )

        assert builder.text.return_value.paginate.call_args.kwargs["page_size"] == 20

    async def test_rechercher_code_vigueur_false_still_requests_full_page(self):
        """Issue #47: avec uniquement_en_vigueur=False, l'élargissement
        interne de pylegifrance ne s'appliquait pas -- la recherche
        s'arrêtait à 5 résultats sans aucune indication."""
        with patch(
            "legifrance_mcp.src.tools.rechercher_code_tool.Code"
        ) as mock_code_cls:
            with_formatter = mock_code_cls.return_value.search.return_value.in_code.return_value.with_formatter.return_value
            with_formatter.text.return_value.paginate.return_value.execute.return_value = []
            await rechercher_code(
                search="x", code_name="Code civil", uniquement_en_vigueur=False
            )

        assert (
            with_formatter.text.return_value.paginate.call_args.kwargs["page_size"]
            == 20
        )

    async def test_rechercher_code_page_only_still_requests_full_page(self):
        """Issue #47: page sans page_size laissait page_size au défaut du
        builder pylegifrance (10) sans indication de pages supplémentaires."""
        with patch(
            "legifrance_mcp.src.tools.rechercher_code_tool.Code"
        ) as mock_code_cls:
            builder = mock_code_cls.return_value.search.return_value.in_code.return_value.with_formatter.return_value
            builder.text.return_value.paginate.return_value.execute.return_value = []
            await rechercher_code(
                search="x",
                code_name="Code civil",
                page=2,
                uniquement_en_vigueur=False,
            )

        kwargs = builder.text.return_value.paginate.call_args.kwargs
        assert kwargs["page_number"] == 2
        assert kwargs["page_size"] == 20

    @pytest.mark.parametrize("invalid", (0, -1))
    async def test_juri_rejects_invalid_page(self, invalid):
        with patch("legifrance_mcp.src.legifrance_client.JuriAPI") as mock_juri_cls:
            result = await rechercher_jurisprudence_judiciaire(search="x", page=invalid)
        assert result["status"] == "error"
        assert "page" in result["error"]
        mock_juri_cls.assert_not_called()

    async def test_texte_legal_rejects_invalid_page(self):
        with patch(
            "legifrance_mcp.src.tools.rechercher_texte_legal_tool.Loda"
        ) as mock_loda_cls:
            result = await rechercher_dans_texte_legal(search="x", page=0)
        assert result["status"] == "error"
        assert "page" in result["error"]
        mock_loda_cls.assert_not_called()

    async def test_rechercher_code_rejects_invalid_page(self):
        with patch(
            "legifrance_mcp.src.tools.rechercher_code_tool.Code"
        ) as mock_code_cls:
            result = await rechercher_code(search="x", code_name="Code civil", page=-3)
        assert result["status"] == "error"
        assert "page" in result["error"]
        mock_code_cls.assert_not_called()

    async def test_juri_hidden_results_note_mentions_page(self):
        """Issue #31: the hidden-results note states which page is shown and
        that more pages may exist when the caller paginates."""
        decision = MagicMock()
        decision.to_markdown.return_value = "## Décision\n\nRésumé"
        with patch("legifrance_mcp.src.legifrance_client.JuriAPI") as mock_juri_cls:
            mock_juri_cls.return_value.search.return_value = [decision] * 12
            result = await rechercher_jurisprudence_judiciaire(
                search="x", page=2, page_size=20
            )
        assert "2 résultat" in result["result"]
        assert "page 2 affichée" in result["result"]
        assert "d'autres pages peuvent exister" in result["result"]
