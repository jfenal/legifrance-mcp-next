"""Unit tests for legifrance_client.py's pure helpers and client construction."""

from unittest.mock import patch

import pytest
from pydantic import SecretStr

from legifrance_mcp.src import legifrance_client as lc


@pytest.fixture(autouse=True)
def reset_cached_clients():
    lc._legifrance_client = None
    lc._judilibre_client = None
    yield
    lc._legifrance_client = None
    lc._judilibre_client = None


class TestApiConfig:
    def test_raises_when_credentials_missing(self, monkeypatch):
        monkeypatch.setattr(lc.settings, "LEGIFRANCE_OAUTH_ID", None)
        monkeypatch.setattr(lc.settings, "LEGIFRANCE_OAUTH_SECRET", None)

        with pytest.raises(ValueError, match="LEGIFRANCE_OAUTH_ID"):
            lc.get_legifrance_client()

    def test_raises_when_secret_empty(self, monkeypatch):
        """A configured-but-empty SecretStr("") must fail like a missing one (#44).

        SecretStr("") is truthy, so a bare `not settings.X` check in _api_config
        would let it through and surface later as an opaque PISTE auth error.
        """
        monkeypatch.setattr(lc.settings, "LEGIFRANCE_OAUTH_ID", "id")
        monkeypatch.setattr(lc.settings, "LEGIFRANCE_OAUTH_SECRET", SecretStr(""))

        with pytest.raises(ValueError, match="LEGIFRANCE_OAUTH_ID"):
            lc.get_legifrance_client()


class TestGetJudilibreClient:
    def test_raises_when_key_id_missing(self, monkeypatch):
        monkeypatch.setattr(lc.settings, "LEGIFRANCE_OAUTH_ID", "id")
        monkeypatch.setattr(lc.settings, "LEGIFRANCE_OAUTH_SECRET", SecretStr("secret"))
        monkeypatch.setattr(lc.settings, "JUDILIBRE_API_KEY", None)

        with pytest.raises(ValueError, match="JUDILIBRE_API_KEY"):
            lc.get_judilibre_client()

    def test_raises_when_key_id_empty(self, monkeypatch):
        """A configured-but-empty key must fail like a missing one (#42/#44).

        SecretStr("") is truthy, so a bare `not settings.X` check would let it
        through and surface later as an opaque Judilibre auth error.
        """
        monkeypatch.setattr(lc.settings, "LEGIFRANCE_OAUTH_ID", "id")
        monkeypatch.setattr(lc.settings, "LEGIFRANCE_OAUTH_SECRET", SecretStr("secret"))
        monkeypatch.setattr(lc.settings, "JUDILIBRE_API_KEY", SecretStr(""))

        with pytest.raises(ValueError, match="JUDILIBRE_API_KEY"):
            lc.get_judilibre_client()

    def test_constructs_and_caches_client(self, monkeypatch):
        monkeypatch.setattr(lc.settings, "LEGIFRANCE_OAUTH_ID", "id")
        monkeypatch.setattr(lc.settings, "LEGIFRANCE_OAUTH_SECRET", SecretStr("secret"))
        monkeypatch.setattr(lc.settings, "JUDILIBRE_API_KEY", SecretStr("key-id"))

        with patch.object(lc, "JudilibreClient") as mock_cls:
            first = lc.get_judilibre_client()
            second = lc.get_judilibre_client()

        assert first is second
        mock_cls.assert_called_once()


class TestResolveCodeName:
    def test_unknown_code_returns_none(self):
        assert lc.resolve_code_name("not a real code") is None


class TestNormalizeTypeRecherche:
    def test_none_passthrough(self):
        assert lc.normalize_type_recherche(None) is None

    def test_maps_legacy_value(self):
        assert lc.normalize_type_recherche("EXPRESSION_EXACTE") == "EXACTE"

    def test_unknown_value_passthrough(self):
        assert lc.normalize_type_recherche("EXACTE") == "EXACTE"


class TestTruncate:
    def test_short_text_unchanged(self):
        assert lc.truncate("short", limit=100) == "short"

    def test_long_text_is_truncated(self):
        text = "x" * 50
        result = lc.truncate(text, limit=10)
        assert result.startswith("x" * 10)
        assert "tronqué" in result


class TestClampPageSize:
    def test_none_passthrough(self):
        assert lc.clamp_page_size(None) is None

    def test_clamps_to_max(self):
        assert lc.clamp_page_size(500) == lc.MAX_PAGE_SIZE


class TestClampPage:
    def test_none_passthrough(self):
        assert lc.clamp_page(None) is None

    def test_valid_page_passthrough(self):
        assert lc.clamp_page(1) == 1
        assert lc.clamp_page(42) == 42

    @pytest.mark.parametrize("invalid", (0, -1, -100))
    def test_rejects_pages_below_one(self, invalid):
        with pytest.raises(ValueError, match="page invalide"):
            lc.clamp_page(invalid)

    def test_rejects_bool(self):
        with pytest.raises(ValueError, match="page invalide"):
            lc.clamp_page(True)

    def test_rejects_non_int(self):
        with pytest.raises(ValueError, match="page invalide"):
            lc.clamp_page("2")  # type: ignore[arg-type]  # exercised as a caller mistake


class TestOkErrHelpers:
    """Issue #30: the shared result-dict helpers must preserve the exact
    shapes every tool has always returned."""

    def test_ok_shape(self):
        result = lc.ok("op", "res", "msg")
        assert result == {
            "status": "success",
            "operation": "op",
            "result": "res",
            "message": "msg",
        }
        assert list(result) == ["status", "operation", "result", "message"]

    def test_err_shape(self):
        result = lc.err("op", "boom", "msg")
        assert result == {
            "status": "error",
            "operation": "op",
            "error": "boom",
            "message": "msg",
        }
        assert list(result) == ["status", "operation", "error", "message"]


class TestFormatResults:
    def test_notes_remaining_results_beyond_the_cap(self):
        results = list(range(lc.MAX_RESULTS_PER_RESPONSE + 3))
        output = lc.format_results(results, lambda n: f"item-{n}")
        assert output.count("item-") == lc.MAX_RESULTS_PER_RESPONSE
        assert "3 résultat" in output

    def test_single_result_gets_the_larger_single_document_budget(self):
        text = "x" * (lc.MAX_CHARS_PER_RESULT + 500)
        output = lc.format_results([text], lambda t: t)
        assert "tronqué" not in output
        assert len(output) == len(text)

    def test_single_result_still_truncates_beyond_the_single_document_budget(self):
        text = "x" * (lc.MAX_CHARS_SINGLE_DOCUMENT + 500)
        output = lc.format_results([text], lambda t: t)
        assert "tronqué" in output

    def test_multiple_results_still_use_the_smaller_per_result_budget(self):
        text = "x" * (lc.MAX_CHARS_PER_RESULT + 500)
        output = lc.format_results([text, text], lambda t: t)
        assert output.count("tronqué") == 2

    def test_hidden_results_note_mentions_page_and_more_pages(self):
        """Issue #31: paginated searches must tell the caller which page is
        shown and that more pages may exist."""
        results = list(range(lc.MAX_RESULTS_PER_RESPONSE + 3))
        output = lc.format_results(results, lambda n: f"item-{n}", page=2, page_size=20)
        assert "page 2 affichée" in output
        assert "d'autres pages peuvent exister" in output
        assert "3 résultat" in output

    def test_hidden_results_note_without_page_args_keeps_old_shape(self):
        results = list(range(lc.MAX_RESULTS_PER_RESPONSE + 3))
        output = lc.format_results(results, lambda n: f"item-{n}")
        assert "3 résultat" in output
        assert "page" not in output


class TestSearchTermVariants:
    """Issue #86: deterministic alternative formulations suggested after an
    empty search, deduplicated against the caller's own wording via _fold."""

    def test_three_word_search_suggests_broadened_variants(self):
        variants = lc.search_term_variants("coupure du moteur")
        assert "du moteur" in variants
        assert "coupure du" in variants

    def test_two_word_search_suggests_the_reorder(self):
        assert lc.search_term_variants("coupure moteur") == ["moteur coupure"]

    def test_plural_is_reduced_to_lemma(self):
        assert lc.search_term_variants("moteurs") == ["moteur"]

    def test_lemma_reduction_targets_the_last_word_only(self):
        # Review finding: mangling every token destroyed invariable words
        # ("sans cause réelle et sérieuse" -> "san caus réell ..."). Only the
        # last word is reduced; the rest of the query is kept verbatim.
        variants = lc.search_term_variants("sans cause réelle et sérieuse")
        assert "cause réelle et sérieuse" in variants
        assert "sans cause réelle et" in variants
        assert all("san " not in v for v in variants)

    def test_last_word_plural_is_reduced_in_multi_word_queries(self):
        variants = lc.search_term_variants("dommages et intérêts")
        assert "dommages et intérêt" in variants

    def test_invariant_word_plus_is_not_mangled(self):
        # "plus" lemmatizes to itself, so the candidate restates the caller's
        # wording and is dropped instead of suggested back as "plu".
        assert lc.search_term_variants("dommages plus") == ["plus dommages"]

    def test_invariant_word_depuis_is_not_mangled(self):
        # Same for "depuis": the dictionary lemma is the word itself.
        assert lc.search_term_variants("dommages depuis") == ["depuis dommages"]

    def test_invariant_legal_words_lemmatize_to_themselves(self):
        # Review finding: the old hand-rolled stoplist mangled legal
        # invariables ("recours" -> "recour", "procès" -> "procè"). simplemma
        # lemmatizes them to themselves, so single-word queries suggest
        # nothing rather than a mangled variant.
        for word in [
            "recours",
            "procès",
            "tiers",
            "permis",
            "accès",
            "fonds",
            "cours",
            "corps",
            "temps",
            "sans",
            "dans",
        ]:
            assert lc.search_term_variants(word) == []

    def test_invariant_word_survives_inside_multi_word_query(self):
        # "recours" is kept verbatim; only "cassation" (already singular)
        # would reduce, and that candidate restates the query -> dropped.
        assert lc.search_term_variants("recours en cassation") == [
            "en cassation",
            "recours en",
        ]

    def test_fold_drops_candidates_that_restate_the_callers_wording(self):
        # Singular-stripping "moteur" folds to itself, so the only candidate
        # is the caller's own wording -- dropped, not suggested back.
        assert lc.search_term_variants("moteur") == []

    def test_limit_caps_the_suggestions(self):
        variants = lc.search_term_variants("a b c d e", limit=2)
        assert len(variants) == 2


class TestEmptySearchGuidance:
    """Issue #86: the actionable empty-result message shared by the search
    tools; the response's result field stays "Aucun résultat." either way."""

    def test_returns_base_message_when_nothing_to_add(self):
        assert lc.empty_search_guidance("Aucun résultat.") == "Aucun résultat."

    def test_composes_sections_in_order(self):
        msg = lc.empty_search_guidance(
            "Aucun article trouvé pour cette recherche.",
            search="coupure moteur",
            retry=["Élargir les termes."],
            redirects=["lister_articles (parcourir le code)"],
            note="NB : les arrêtés ne sont pas couverts.",
        )
        lines = msg.splitlines()
        assert lines[0] == "Aucun article trouvé pour cette recherche."
        assert "Pistes pour relancer :" in lines
        assert "- Élargir les termes." in lines
        assert "« moteur coupure »" in msg
        assert "Outils voisins : lister_articles (parcourir le code)." in msg
        assert msg.endswith("NB : les arrêtés ne sont pas couverts.")

    def test_no_variants_without_a_search(self):
        msg = lc.empty_search_guidance(
            "Aucun texte trouvé pour cette recherche.", retry=["Élargir."]
        )
        assert "formulations" not in msg
        assert "- Élargir." in msg
