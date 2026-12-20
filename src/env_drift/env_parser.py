"""Parser for ``.env.example`` style template files.

The parser is intentionally small and forgiving. It understands:

* ``KEY=value`` and ``KEY=`` assignments
* an optional ``export`` prefix
* blank lines and ``# comments``
* inline comments (``KEY=value # note``)
* single- and double-quoted values, including values that span several lines

Only the *keys* matter to env-drift, but values are parsed anyway so that quoted
values containing ``#`` or ``=`` (or whole lines inside a multi-line value) can
never be mistaken for comments or keys.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

_ASSIGNMENT_RE = re.compile(r"^\s*(?:export\s+)?(?P<key>[A-Za-z_][A-Za-z0-9_]*)\s*=(?P<rest>.*)$")
_INLINE_COMMENT_RE = re.compile(r"\s+#.*$")
_QUOTES = ("'", '"')


@dataclass(frozen=True)
class EnvEntry:
    """A single ``KEY=value`` assignment found in a template file."""

    key: str
    line: int
    value: str = ""


@dataclass
class EnvFile:
    """The parsed contents of an env template, in file order."""

    entries: list[EnvEntry] = field(default_factory=list)

    def first_lines(self) -> dict[str, int]:
        """Map every distinct key to the line of its first definition (file order)."""
        first: dict[str, int] = {}
        for entry in self.entries:
            first.setdefault(entry.key, entry.line)
        return first

    def duplicates(self) -> dict[str, list[int]]:
        """Map every key defined more than once to all of its line numbers."""
        lines: dict[str, list[int]] = {}
        for entry in self.entries:
            lines.setdefault(entry.key, []).append(entry.line)
        return {key: found for key, found in lines.items() if len(found) > 1}


def _find_closing_quote(text: str, quote: str, start: int = 0) -> int:
    """Return the index of the closing ``quote`` in ``text`` or ``-1``.

    Backslash escapes are honoured inside double quotes only, mirroring the
    behaviour of common dotenv implementations.
    """
    index = start
    while index < len(text):
        char = text[index]
        if quote == '"' and char == "\\":
            index += 2
            continue
        if char == quote:
            return index
        index += 1
    return -1


def _read_multiline_quoted(
    first_part: str, quote: str, lines: Sequence[str], next_index: int
) -> tuple[str, int] | None:
    """Collect a quoted value that continues onto the following lines.

    Args:
        first_part: Text after the opening quote on the key's own line.
        quote: The opening quote character.
        lines: All lines of the file.
        next_index: Index (0-based) of the line after the key's line.

    Returns:
        ``(value, extra_lines_consumed)``, or ``None`` if the closing quote does
        not appear anywhere in the rest of the file.
    """
    parts = [first_part]
    for offset in range(next_index, len(lines)):
        end = _find_closing_quote(lines[offset], quote)
        if end != -1:
            parts.append(lines[offset][:end])
            return "\n".join(parts), offset - next_index + 1
        parts.append(lines[offset])
    return None


def _read_value(rest: str, lines: Sequence[str], next_index: int) -> tuple[str, int]:
    """Parse the value that follows ``=``.

    Args:
        rest: Text after the ``=`` on the key's own line.
        lines: All lines of the file.
        next_index: Index (0-based) of the line after the key's line.

    Returns:
        A ``(value, extra_lines_consumed)`` tuple. ``extra_lines_consumed`` is
        non-zero only for quoted values that continue onto following lines.
    """
    stripped = rest.lstrip()

    if stripped[:1] in _QUOTES:
        quote = stripped[0]
        end = _find_closing_quote(stripped, quote, 1)
        if end != -1:
            return stripped[1:end], 0

        multiline = _read_multiline_quoted(stripped[1:], quote, lines, next_index)
        if multiline is not None:
            return multiline

        # EXPLICIT FALLBACK: the opening quote is never closed, neither on this
        # line nor anywhere later in the file. Do NOT consume any further lines
        # (that would silently swallow every key that follows). Instead fall
        # through and parse the text as an ordinary unquoted value, quote
        # character included, so only this one line is affected.

    if stripped.startswith("#"):
        return "", 0
    return _INLINE_COMMENT_RE.sub("", stripped).strip(), 0


def parse_env_text(text: str) -> EnvFile:
    """Parse the text of an env template.

    Args:
        text: Raw file contents.

    Returns:
        An :class:`EnvFile` whose entries keep their 1-based line numbers.
    """
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    entries: list[EnvEntry] = []
    index = 0
    while index < len(lines):
        raw = lines[index]
        line_number = index + 1
        index += 1

        stripped = raw.strip()
        if not stripped or stripped.startswith("#"):
            continue

        match = _ASSIGNMENT_RE.match(raw)
        if match is None:
            continue

        value, consumed = _read_value(match.group("rest"), lines, index)
        index += consumed
        entries.append(EnvEntry(key=match.group("key"), line=line_number, value=value))
    return EnvFile(entries=entries)


def parse_env_file(path: Path) -> EnvFile:
    """Read and parse an env template from disk.

    Raises:
        OSError: If the file cannot be read.
        UnicodeDecodeError: If the file is not valid UTF-8.
    """
    return parse_env_text(Path(path).read_text(encoding="utf-8-sig"))
