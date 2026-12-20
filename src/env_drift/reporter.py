"""Rendering of drift reports as human readable text or JSON."""

from __future__ import annotations

import json
import os
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from env_drift import __version__
from env_drift.comparer import DriftReport

#: Maximum number of ``file:line`` references printed per missing variable in text mode.
MAX_REFERENCES_SHOWN = 5

_BOLD = "1"
_DIM = "2"
_RED = "31"
_GREEN = "32"
_YELLOW = "33"


@dataclass(frozen=True)
class RunInfo:
    """Context about a run that reporters need besides the report itself."""

    example: str
    src: str
    files_scanned: int = 0
    files_skipped: int = 0
    unused_is_error: bool = True


def should_use_color(stream: Any, environ: Mapping[str, str] | None = None) -> bool:
    """Whether ANSI colors should be written to ``stream``.

    Colors are used only for interactive terminals, never when ``NO_COLOR`` is set
    to a non-empty value (https://no-color.org) and never for ``TERM=dumb``.
    """
    env = os.environ if environ is None else environ
    if env.get("NO_COLOR"):
        return False
    if env.get("TERM") == "dumb":
        return False
    isatty = getattr(stream, "isatty", None)
    return bool(isatty and isatty())


def _paint(text: str, enabled: bool, *codes: str) -> str:
    """Wrap ``text`` in ANSI escape codes when ``enabled``."""
    if not enabled:
        return text
    return f"\033[{';'.join(codes)}m{text}\033[0m"


def _count(number: int, noun: str) -> str:
    """Format ``number`` with a naively pluralised ``noun``."""
    return f"{number} {noun}" if number == 1 else f"{number} {noun}s"


def render_text(report: DriftReport, info: RunInfo, *, use_color: bool = False) -> str:
    """Render a report as plain text (ASCII only, optionally colored).

    Args:
        report: The comparison result.
        info: Run context.
        use_color: Emit ANSI colors.

    Returns:
        The full output, terminated by a newline.
    """

    def paint(text: str, *codes: str) -> str:
        return _paint(text, use_color, *codes)

    lines = [
        paint(f"env-drift {__version__}", _BOLD),
        paint(
            f"Comparing {info.example} against {info.src} "
            f"({_count(info.files_scanned, 'file')} scanned)",
            _DIM,
        ),
    ]

    if report.missing:
        lines.append("")
        lines.append(
            paint(
                f"[MISSING] {_count(len(report.missing), 'variable')} used in code "
                f"but not defined in {info.example}",
                _BOLD,
                _RED,
            )
        )
        for name, usages in report.missing.items():
            lines.append(f"  {name}")
            for usage in usages[:MAX_REFERENCES_SHOWN]:
                lines.append(paint(f"    {usage.reference}", _DIM))
            hidden = len(usages) - MAX_REFERENCES_SHOWN
            if hidden > 0:
                lines.append(paint(f"    ... and {hidden} more", _DIM))

    if report.unused:
        header = (
            f"[UNUSED] {_count(len(report.unused), 'variable')} defined in {info.example} "
            "but never used in code"
        )
        if not info.unused_is_error:
            header += " (warning)"
        lines.append("")
        lines.append(paint(header, _BOLD, _RED if info.unused_is_error else _YELLOW))
        for name, line in report.unused.items():
            lines.append(f"  {name}  " + paint(f"({info.example}:{line})", _DIM))

    if report.duplicates:
        lines.append("")
        lines.append(
            paint(
                f"[DUPLICATE] {_count(len(report.duplicates), 'variable')} defined more than "
                f"once in {info.example}",
                _BOLD,
                _RED,
            )
        )
        for name, found in report.duplicates.items():
            lines.append(f"  {name}  " + paint(f"(lines {', '.join(map(str, found))})", _DIM))

    problems = []
    if report.missing:
        problems.append(f"{len(report.missing)} missing")
    if report.unused and info.unused_is_error:
        problems.append(f"{len(report.unused)} unused")
    if report.duplicates:
        problems.append(f"{len(report.duplicates)} duplicate")

    lines.append("")
    if problems:
        lines.append(paint(f"FAIL: drift detected ({', '.join(problems)})", _BOLD, _RED))
    else:
        summary = "OK: no drift detected"
        if report.unused:
            summary += f" ({_count(len(report.unused), 'unused variable')} reported as warning)"
        lines.append(paint(summary, _BOLD, _GREEN))

    return "\n".join(lines) + "\n"


def render_json(report: DriftReport, info: RunInfo, *, exit_code: int) -> str:
    """Render a report as a JSON document (pretty printed, newline terminated).

    Args:
        report: The comparison result.
        info: Run context.
        exit_code: The exit code the process will finish with.
    """
    payload: dict[str, Any] = {
        "version": __version__,
        "example": info.example,
        "src": info.src,
        "drift": exit_code == 1,
        "exit_code": exit_code,
        "unused_is_error": info.unused_is_error,
        "summary": {
            "missing": len(report.missing),
            "unused": len(report.unused),
            "duplicates": len(report.duplicates),
            "files_scanned": info.files_scanned,
            "files_skipped": info.files_skipped,
        },
        "missing": [
            {
                "name": name,
                "references": [{"file": u.path, "line": u.line} for u in usages],
            }
            for name, usages in report.missing.items()
        ],
        "unused": [{"name": name, "line": line} for name, line in report.unused.items()],
        "duplicates": [{"name": name, "lines": lines} for name, lines in report.duplicates.items()],
    }
    return json.dumps(payload, indent=2) + "\n"
