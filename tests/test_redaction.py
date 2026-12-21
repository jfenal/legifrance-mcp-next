"""Tests for the shared text-redaction helper."""

import logging
import sys

from legifrance_mcp.utils.redaction import RedactFilter, redact


class TestRedact:
    def test_none_passthrough(self):
        assert redact(None) is None

    def test_empty_string_passthrough(self):
        assert redact("") == ""

    def test_redacts_email(self):
        assert redact("contact jane.doe@example.com") == "contact [redacted-email]"

    def test_redacts_path(self):
        assert redact("file at /home/user/secret/doc.txt") == "file at [redacted-path]"

    def test_redacts_long_token(self):
        assert redact("id 1a2B3c4D5e6F7g8H9i0J1k2L3m4N") == "id [redacted-id]"

    def test_redacts_token_with_dots_and_tildes(self):
        """generate_random_string() secrets can contain . and ~."""
        secret = "AbC.dEf~GhI.JkL.MnO.PqR.StU.VwX.0123456789"
        assert redact(f"secret {secret}") == "secret [redacted-id]"

    def test_preserve_keeps_known_tokens_unredacted(self):
        text = "called rechercher_jurisprudence_judilibre with bad params"
        result = redact(
            text, preserve=frozenset({"rechercher_jurisprudence_judilibre"})
        )
        assert result is not None
        assert "rechercher_jurisprudence_judilibre" in result
        assert "[redacted-id]" not in result

    def test_clean_text_unchanged(self):
        text = "tool returned an empty result"
        assert redact(text) == text


class TestRedactFilter:
    def test_redacts_exc_info_traceback(self):
        """Secrets inside stdlib exception tracebacks must be redacted."""
        secret = "SuperSecretTokenValue1234567890"
        try:
            raise RuntimeError(f"failed with {secret} and alice@example.com")
        except RuntimeError:
            record = logging.LogRecord(
                name="test",
                level=logging.ERROR,
                pathname=__file__,
                lineno=1,
                msg="boom",
                args=(),
                exc_info=sys.exc_info(),
            )

        assert RedactFilter().filter(record) is True
        assert record.exc_info is None
        assert record.exc_text is not None
        assert secret not in record.exc_text
        assert "alice@example.com" not in record.exc_text
        assert "[redacted-id]" in record.exc_text
        assert "[redacted-email]" in record.exc_text
