"""Tests for the Légifrance/Judilibre search tools.

Ported from the standalone legifrance-mcp project (jfenal/legifrance-mcp),
adapted to this template's dict-return tool convention.
"""

import inspect
from datetime import datetime
from typing import Any, Dict
from unittest.mock import MagicMock, patch

import pytest
from pydantic import SecretStr
from pylegifrance.models.code.enum import TypeChampCode

from legifrance_mcp.src.tools.get_article_tool import get_article
from legifrance_mcp.src.tools.get_text_history_tool import (
    AmbiguousTextError,
    _resolve_loda_text,
    get_text_history,
)
from legifrance_mcp.src.tools.rechercher_code_tool import rechercher_code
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
            builder.text.return_value.paginate.return_value.execute.return_value = [
                article
            ] * 12
            result = await rechercher_code(
                search="x", code_name="Code civil", page_size=20
            )
        assert "page 1 affichée" in result["result"]
        assert "d'autres pages peuvent exister" in result["result"]

    async def test_largest_page_uses_max_page_size(self):
        with patch(
            "legifrance_mcp.src.tools.rechercher_code_tool.Code"
        ) as mock_code_cls:
            builder = mock_code_cls.return_value.search.return_value.in_code.return_value.with_formatter.return_value.with_legal_status.return_value
            builder.text.return_value.execute.return_value = []
            await rechercher_code(search="x", code_name="Code civil", largest_page=True)
        builder.text.return_value.paginate.assert_called_once_with(page_size=20)

    async def test_unexpected_exception_returns_error_dict(self):
        with patch(
            "legifrance_mcp.src.tools.rechercher_code_tool.Code",
            side_effect=RuntimeError("boom"),
        ):
            result = await rechercher_code(search="x", code_name="Code civil")
        assert result["status"] == "error"
        assert "boom" in result["error"]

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
            with_formatter.text.return_value.execute.return_value = []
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


class TestRechercherTexteLegal:
    async def test_no_results_returns_explicit_message(self):
        with patch(
            "legifrance_mcp.src.tools.rechercher_texte_legal_tool.Loda"
        ) as mock_loda_cls:
            mock_loda_cls.return_value.search.return_value = []
            result = await rechercher_dans_texte_legal(search="zzzzz")
        assert result["result"] == "Aucun résultat."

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


class TestRechercherJurisprudenceJudiciaire:
    async def test_no_results_returns_explicit_message(self):
        with patch("legifrance_mcp.src.legifrance_client.JuriAPI") as mock_juri_cls:
            mock_juri_cls.return_value.search.return_value = []
            result = await rechercher_jurisprudence_judiciaire(search="zzzzz")
        assert result["result"] == "Aucun résultat."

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
            builder = mock_code_cls.return_value.search.return_value.in_code.return_value.with_formatter.return_value.with_legal_status.return_value
            builder.text.return_value.execute.return_value = []
            await rechercher_code(search="x", code_name="Code civil", page=2)

        assert builder.text.return_value.paginate.call_args.kwargs["page_number"] == 2

    async def test_rechercher_code_default_page_is_one(self):
        with patch(
            "legifrance_mcp.src.tools.rechercher_code_tool.Code"
        ) as mock_code_cls:
            builder = mock_code_cls.return_value.search.return_value.in_code.return_value.with_formatter.return_value.with_legal_status.return_value
            builder.text.return_value.execute.return_value = []
            await rechercher_code(search="x", code_name="Code civil")

        # paginate() not called at all -> the builder's own default
        # (page_number=1) applies.
        builder.text.return_value.paginate.assert_not_called()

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
