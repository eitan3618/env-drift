"""Source code scanner that finds environment variable usages.

The scanner is regex based on purpose: it is fast, dependency free and good
enough for the access patterns that matter in practice. It does not parse
source code, so dynamic access (``process.env[name]``) is not detected.
"""

from __future__ import annotations

import fnmatch
import os
import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from functools import cache
from pathlib import Path, PurePosixPath

DEFAULT_IGNORE_DIRS = frozenset(
    {
        ".git",
        "node_modules",
        ".venv",
        "venv",
        "__pycache__",
        "dist",
        "build",
        ".next",
        "coverage",
    }
)

#: Files larger than this are skipped (minified bundles, data dumps, ...).
MAX_FILE_BYTES = 2 * 1024 * 1024

_BINARY_SNIFF_BYTES = 8192
_NAME = r"(?P<name>[A-Za-z_][A-Za-z0-9_]*)"

_JS_PATTERNS = (
    re.compile(r"(?<![\w$.])process\.env\." + _NAME),
    re.compile(r"""(?<![\w$.])process\.env\[\s*(['"`])""" + _NAME + r"""\1\s*\]"""),
    re.compile(r"(?<![\w$.])import\.meta\.env\." + _NAME),
    re.compile(r"""(?<![\w$.])import\.meta\.env\[\s*(['"`])""" + _NAME + r"""\1\s*\]"""),
)

_PY_PATTERNS = (
    re.compile(r"""(?<![\w.])os\.getenv\(\s*(['"])""" + _NAME + r"""\1"""),
    re.compile(r"""(?<![\w.])os\.environ\.get\(\s*(['"])""" + _NAME + r"""\1"""),
    re.compile(r"""(?<![\w.])os\.environ\[\s*(['"])""" + _NAME + r"""\1\s*\]"""),
)


@dataclass(frozen=True)
class _Language:
    """Per-language scanning rules."""

    patterns: tuple[re.Pattern[str], ...]
    line_comment: str
    string_quotes: str
    #: ``(open, close)`` markers of block comments, or ``None`` if the language has none.
    block_comment: tuple[str, str] | None = None
    #: Lines starting with one of these are skipped when not inside a block comment
    #: (stray ``* text`` continuation lines of a JSDoc block the scanner lost track of).
    comment_line_prefixes: tuple[str, ...] = ()


_JS = _Language(
    patterns=_JS_PATTERNS,
    line_comment="//",
    string_quotes="'\"`",
    block_comment=("/*", "*/"),
    comment_line_prefixes=("*",),
)
_PY = _Language(patterns=_PY_PATTERNS, line_comment="#", string_quotes="'\"")

#: File extension (lower case, with dot) -> scanning rules.
LANGUAGES: dict[str, _Language] = {
    **{ext: _JS for ext in (".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs")},
    ".py": _PY,
}
SUPPORTED_EXTENSIONS = frozenset(LANGUAGES)


@dataclass(frozen=True)
class EnvUsage:
    """One place in the source tree where an environment variable is read."""

    name: str
    path: str
    line: int

    @property
    def reference(self) -> str:
        """The ``path:line`` form used in reports."""
        return f"{self.path}:{self.line}"


@dataclass
class ScanResult:
    """Everything found while scanning a source tree."""

    usages: list[EnvUsage] = field(default_factory=list)
    files_scanned: int = 0
    files_skipped: int = 0


@cache
def _tokenizers(
    language: _Language,
) -> tuple[tuple[str, ...], re.Pattern[str], dict[str, re.Pattern[str]]]:
    """Build (and cache) what ``_strip_comments`` needs to jump between tokens.

    Returns:
        The literal comment-start markers (for a cheap "is there any comment?"
        check), a pattern matching whatever can start a string or a comment, and,
        for each string quote, a pattern matching a backslash or that closing quote.
    """
    comment_markers = (language.line_comment,)
    if language.block_comment:
        comment_markers += (language.block_comment[0],)
    starts = [re.escape(quote) for quote in language.string_quotes]
    starts.append(re.escape(language.line_comment))
    if language.block_comment:
        starts.append(re.escape(language.block_comment[0]))
    inside_string = {
        quote: re.compile("[\\\\" + re.escape(quote) + "]") for quote in language.string_quotes
    }
    return comment_markers, re.compile("|".join(starts)), inside_string


def _strip_comments(line: str, language: _Language, in_block: bool) -> tuple[str, bool]:
    """Remove comments from one line of source code.

    Comment markers inside single-line string literals (``"http://x"``) are not
    comments. Block comment state is carried across lines by the caller.

    Args:
        line: One line of source code.
        language: Scanning rules, which define the comment markers.
        in_block: Whether the line starts inside a block comment.

    Returns:
        ``(code, in_block)``: the line without comments, and whether the line
        ends inside a block comment.
    """
    block = language.block_comment
    comment_markers, starts, inside_string = _tokenizers(language)
    if not in_block and not any(marker in line for marker in comment_markers):
        return line, False  # fast path: nothing here can be a comment

    code: list[str] = []
    index = 0
    while index < len(line):
        if in_block:
            assert block is not None  # in_block can only become true for block languages
            end = line.find(block[1], index)
            if end == -1:
                return "".join(code), True
            index = end + len(block[1])
            in_block = False
            code.append(" ")  # a comment still separates tokens
            continue

        match = starts.search(line, index)
        if match is None:
            code.append(line[index:])
            break
        code.append(line[index : match.start()])
        token = match.group()
        index = match.end()

        if token in inside_string:
            # Copy the string literal verbatim, honouring backslash escapes.
            code.append(token)
            while index < len(line):
                closing = inside_string[token].search(line, index)
                if closing is None:
                    code.append(line[index:])
                    index = len(line)
                elif closing.group() == "\\":
                    code.append(line[index : closing.end() + 1])
                    index = closing.end() + 1
                else:
                    code.append(line[index : closing.end()])
                    index = closing.end()
                    break
        elif block and token == block[0]:
            in_block = True
        else:  # line comment: the rest of the line is ignored
            break
    return "".join(code), in_block


def scan_text(text: str, path: str, extension: str | None = None) -> list[EnvUsage]:
    """Find environment variable reads in a piece of source code.

    Args:
        text: Source code.
        path: Path used in the returned usages (should be relative and POSIX style).
        extension: File extension (``".py"``) that selects the language. Defaults
            to the suffix of ``path``.

    Returns:
        Usages in line order. Unsupported extensions yield an empty list.
    """
    suffix = extension if extension is not None else PurePosixPath(path).suffix
    language = LANGUAGES.get(suffix.lower())
    if language is None:
        return []

    usages: list[EnvUsage] = []
    in_block = False
    for line_number, line in enumerate(text.split("\n"), start=1):
        started_in_block = in_block
        code, in_block = _strip_comments(line, language, in_block)
        if not code.strip():
            continue
        if (
            not started_in_block
            and language.comment_line_prefixes
            and line.lstrip().startswith(language.comment_line_prefixes)
        ):
            continue

        seen: set[str] = set()
        for pattern in language.patterns:
            for match in pattern.finditer(code):
                name = match.group("name")
                if name in seen:
                    continue
                seen.add(name)
                usages.append(EnvUsage(name=name, path=path, line=line_number))
    return usages


def read_source_text(path: Path) -> str | None:
    """Read a source file, or return ``None`` if it should be skipped.

    Files are skipped when they cannot be read, are too large, or look binary.
    """
    try:
        if path.stat().st_size > MAX_FILE_BYTES:
            return None
        data = path.read_bytes()
    except OSError:
        return None
    if b"\x00" in data[:_BINARY_SNIFF_BYTES]:
        return None
    return data.decode("utf-8-sig", errors="replace")


def _expand_pattern(pattern: str) -> tuple[str, ...]:
    """Turn a user supplied ignore glob into the fnmatch variants to try."""
    cleaned = pattern.strip().replace("\\", "/")
    while cleaned.startswith("./"):
        cleaned = cleaned[2:]
    cleaned = cleaned.rstrip("/")
    if not cleaned:
        return ()
    variants = [cleaned, cleaned + "/*"]
    if cleaned.startswith("**/"):
        variants.extend([cleaned[3:], cleaned[3:] + "/*"])
    return tuple(variants)


def _is_ignored(relative: str, name: str, patterns: tuple[str, ...]) -> bool:
    """Whether a path (or its basename) matches any ignore pattern."""
    return any(
        fnmatch.fnmatchcase(relative, pattern) or fnmatch.fnmatchcase(name, pattern)
        for pattern in patterns
    )


def _scan_one(file_path: Path, display_path: str, result: ScanResult) -> None:
    """Scan a single file and fold the outcome into ``result``."""
    text = read_source_text(file_path)
    if text is None:
        result.files_skipped += 1
        return
    result.files_scanned += 1
    result.usages.extend(scan_text(text, display_path))


def scan_path(
    root: Path,
    ignore_globs: Iterable[str] = (),
    ignore_dirs: Iterable[str] = DEFAULT_IGNORE_DIRS,
) -> ScanResult:
    """Scan a directory tree (or a single file) for environment variable usages.

    Args:
        root: Directory to walk, or a single source file.
        ignore_globs: Extra glob patterns, matched against the path relative to
            ``root`` and against each file or directory name.
        ignore_dirs: Directory names that are never entered.

    Returns:
        A :class:`ScanResult` with usages sorted by path, line and name.
    """
    root = Path(root)
    result = ScanResult()

    if root.is_file():
        _scan_one(root, root.name, result)
        return result

    patterns = tuple(variant for glob in ignore_globs for variant in _expand_pattern(glob))
    skipped_dir_names = frozenset(ignore_dirs)

    for current, dir_names, file_names in os.walk(root):
        relative_dir = Path(current).relative_to(root)

        # Pruning ``dir_names`` in place stops os.walk from descending into them.
        dir_names[:] = sorted(
            name
            for name in dir_names
            if name not in skipped_dir_names
            and not _is_ignored((relative_dir / name).as_posix(), name, patterns)
        )

        for name in sorted(file_names):
            if os.path.splitext(name)[1].lower() not in SUPPORTED_EXTENSIONS:
                continue
            relative = (relative_dir / name).as_posix()
            if _is_ignored(relative, name, patterns):
                continue
            _scan_one(Path(current) / name, relative, result)

    result.usages.sort(key=lambda usage: (usage.path, usage.line, usage.name))
    return result
