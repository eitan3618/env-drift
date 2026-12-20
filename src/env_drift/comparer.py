"""Comparison between variables used in code and variables documented in a template."""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path

from env_drift.env_parser import EnvFile
from env_drift.scanner import EnvUsage

#: Name of the optional file listing variables that env-drift should never report.
IGNORE_FILE_NAME = ".envdriftignore"

_SEPARATOR_RE = re.compile(r"[,\s]+")


@dataclass
class DriftReport:
    """The result of comparing code against an env template.

    Attributes:
        missing: Variables used in code but absent from the template, mapped to
            every place they are used. Sorted by name.
        unused: Variables defined in the template but never used in code, mapped
            to the line of their first definition. In template order.
        duplicates: Variables defined more than once in the template, mapped to
            all of their line numbers. In template order.
    """

    missing: dict[str, list[EnvUsage]] = field(default_factory=dict)
    unused: dict[str, int] = field(default_factory=dict)
    duplicates: dict[str, list[int]] = field(default_factory=dict)

    def issue_count(self, *, unused_is_error: bool = True) -> int:
        """Number of findings that count as drift.

        Args:
            unused_is_error: When ``False`` unused variables are only warnings
                and are not counted.
        """
        count = len(self.missing) + len(self.duplicates)
        if unused_is_error:
            count += len(self.unused)
        return count

    def has_drift(self, *, unused_is_error: bool = True) -> bool:
        """Whether the report contains at least one finding that counts as drift."""
        return self.issue_count(unused_is_error=unused_is_error) > 0


def compare(
    env_file: EnvFile,
    usages: Iterable[EnvUsage],
    ignore_vars: Iterable[str] = (),
) -> DriftReport:
    """Compare variables used in code with those defined in a template.

    Args:
        env_file: The parsed template.
        usages: Variable usages found in source code.
        ignore_vars: Variable names excluded from every category.

    Returns:
        A deterministic :class:`DriftReport`.
    """
    ignored = frozenset(ignore_vars)

    used: dict[str, list[EnvUsage]] = {}
    for usage in usages:
        if usage.name not in ignored:
            used.setdefault(usage.name, []).append(usage)

    defined = {key: line for key, line in env_file.first_lines().items() if key not in ignored}

    missing = {
        name: sorted(used[name], key=lambda u: (u.path, u.line))
        for name in sorted(used)
        if name not in defined
    }
    unused = {key: line for key, line in defined.items() if key not in used}
    duplicates = {key: lines for key, lines in env_file.duplicates().items() if key not in ignored}
    return DriftReport(missing=missing, unused=unused, duplicates=duplicates)


def parse_var_list(values: Iterable[str]) -> set[str]:
    """Split comma (or whitespace) separated variable lists into a set of names."""
    names: set[str] = set()
    for value in values:
        names.update(part for part in _SEPARATOR_RE.split(value) if part)
    return names


def parse_ignore_file_text(text: str) -> set[str]:
    """Parse the contents of a ``.envdriftignore`` file.

    One variable per line; ``#`` starts a comment (also after a name).
    """
    names: set[str] = set()
    for line in text.splitlines():
        names.update(parse_var_list([line.split("#", 1)[0]]))
    return names


def load_ignore_file(path: Path) -> set[str]:
    """Read a ``.envdriftignore`` file.

    Raises:
        OSError: If the file cannot be read.
        UnicodeDecodeError: If the file is not valid UTF-8.
    """
    return parse_ignore_file_text(Path(path).read_text(encoding="utf-8-sig"))
