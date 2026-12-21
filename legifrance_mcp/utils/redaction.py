"""Shared text-redaction helpers.

Strips ID-like tokens, emails, and file paths from free text before it
reaches a log entry or any other place a human might read it. Ported
from google-workspace-mcp's redaction module (same rationale: feedback
free-text fields can embed an identifier, email, or local path that has
no business leaving the machine).
"""

import logging
import re
from typing import Any, MutableMapping

_EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+\.[A-Za-z]{2,}")
_PATH_RE = re.compile(r"(?:[A-Za-z]:)?(?:[\\/][\w.\-]+){2,}")
# Alphabet mirrors generate_random_string(): secrets may contain . and ~,
# which would otherwise let a secret split into surviving sub-threshold parts.
_LONG_TOKEN_RE = re.compile(r"\b[A-Za-z0-9_.~-]{20,}\b")

# Public tool names that appear in log messages and must survive
# redaction even though they match the long-token shape (they are
# public API surface, not secrets). Keep in sync with the tools
# registered in src/mcp.py::_register_mcp_tools.
TOOL_NAMES: frozenset[str] = frozenset(
    {
        "rechercher_code",
        "get_article",
        "lister_articles",
        "rechercher_dans_plusieurs_codes",
        "rechercher_dans_texte_legal",
        "rechercher_jurisprudence_judiciaire",
        "rechercher_jurisprudence_administrative",
        "rechercher_jurisprudence_judilibre",
        "get_text_history",
        "legifrance_feedback",
    }
)


def redact(text: str | None, *, preserve: frozenset[str] | None = None) -> str | None:
    """Strip ID-like tokens, emails, and file paths from `text`.

    Only structural facts should survive: tool name, HTTP status,
    exception type, sanitized message -- never raw request args or
    document/case-law content.

    `preserve`: exact tokens that must survive the long-ID-token pass
    unredacted even though they match its length/shape (e.g. real MCP
    tool names, which are indistinguishable from a random ID by regex
    shape alone once they exceed the length threshold).
    """
    if not text:
        return text
    preserve = preserve or frozenset()
    text = _EMAIL_RE.sub("[redacted-email]", text)
    text = _PATH_RE.sub("[redacted-path]", text)
    text = _LONG_TOKEN_RE.sub(
        lambda m: m.group(0) if m.group(0) in preserve else "[redacted-id]", text
    )
    return text


def redact_event(
    logger: Any, method_name: str, event_dict: MutableMapping[str, Any]
) -> MutableMapping[str, Any]:
    """Structlog processor: redact secrets/PII from every string value.

    Applied to the whole event (message *and* kwargs) so neither
    f-string-interpolated exceptions nor structured keyword arguments
    can carry tokens, emails, or paths into logs -- including the
    API/OAuth log paths, which handle bearer tokens and user identity.
    Known tool names are preserved (they are indistinguishable from
    random IDs by regex shape alone, but are public API surface).

    Non-string values (ints, bools, None, nested containers) pass
    through untouched.
    """
    for key, value in event_dict.items():
        if isinstance(value, str):
            event_dict[key] = redact(value, preserve=TOOL_NAMES)
    return event_dict


class RedactFilter(logging.Filter):
    """logging.Filter that redacts secrets/PII from plain stdlib log records.

    `redact_event` only covers records that travel the structlog processor
    chain. Third-party libraries (httpx, urllib3, ...) and any direct
    `logging.getLogger()` caller write through plain stdlib loggers, whose
    records reach the root handlers untouched -- so a token or PII a library
    interpolates into a message would land in stderr/the log file verbatim.
    Attaching this filter to the root handlers closes that gap whatever the
    emitting logger is.

    Idempotent by construction: the same regexes and the same `preserve` set
    run on both passes, and the `[redacted-*]` markers themselves are too
    short to match `_LONG_TOKEN_RE`, so records that already went through
    `redact_event` are not mangled by a second pass.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        """Redact the record's message and traceback in place; never drops the record."""
        message = record.getMessage()
        redacted = redact(message, preserve=TOOL_NAMES)
        if redacted is not None and redacted != message:
            record.msg = redacted
            # Drop the args so the formatter cannot re-interpolate the
            # original (unredacted) values into the message we just replaced.
            record.args = ()
        if record.exc_info and not record.exc_text:
            formatter = logging.Formatter()
            exc_text = formatter.formatException(record.exc_info)
            record.exc_text = redact(exc_text, preserve=TOOL_NAMES)
            record.exc_info = None
        return True
