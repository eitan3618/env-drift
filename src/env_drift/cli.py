"""Command line interface for env-drift."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

from env_drift import __version__
from env_drift.comparer import IGNORE_FILE_NAME, compare, load_ignore_file, parse_var_list
from env_drift.env_parser import parse_env_file
from env_drift.reporter import RunInfo, render_json, render_text, should_use_color
from env_drift.scanner import scan_path

EXIT_OK = 0
EXIT_DRIFT = 1
EXIT_USAGE = 2

_EPILOG = """\
exit codes:
  0  in sync (or only warnings because of --allow-unused)
  1  drift detected
  2  usage or configuration error

Variables can also be ignored via a .envdriftignore file (one name per line,
'#' starts a comment) in the current directory or in the --src directory.
"""


def build_parser() -> argparse.ArgumentParser:
    """Create the argument parser."""
    parser = argparse.ArgumentParser(
        prog="env-drift",
        description=(
            "Detect drift between environment variables used in source code and "
            "those documented in .env.example."
        ),
        epilog=_EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
        allow_abbrev=False,
    )
    parser.add_argument(
        "--example",
        default=".env.example",
        metavar="FILE",
        help="env template to compare against (default: .env.example)",
    )
    parser.add_argument(
        "--src",
        default=".",
        metavar="PATH",
        help="directory (or single file) to scan (default: current directory)",
    )
    parser.add_argument(
        "--format",
        choices=("text", "json"),
        default="text",
        help="output format (default: text)",
    )

    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--strict",
        action="store_true",
        help="unused variables always count as drift (this is already the default)",
    )
    mode.add_argument(
        "--allow-unused",
        action="store_true",
        help="report unused variables as warnings only; they no longer cause exit code 1",
    )

    parser.add_argument(
        "--ignore",
        action="append",
        default=[],
        metavar="GLOB",
        help="extra glob or directory name to skip while scanning; may be repeated",
    )
    parser.add_argument(
        "--ignore-vars",
        action="append",
        default=[],
        metavar="NAMES",
        help="comma-separated variables to ignore, e.g. NODE_ENV,CI; may be repeated",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    return parser


def collect_ignored_vars(cli_values: Sequence[str], src_path: Path) -> set[str]:
    """Merge ``--ignore-vars`` with the contents of any ``.envdriftignore`` files.

    The file is looked up in the current directory and in the scanned directory.

    Raises:
        OSError: If an existing ignore file cannot be read.
        UnicodeDecodeError: If an existing ignore file is not valid UTF-8.
    """
    ignored = parse_var_list(cli_values)

    src_dir = src_path if src_path.is_dir() else src_path.parent
    seen: set[Path] = set()
    for directory in (Path.cwd(), src_dir):
        candidate = directory / IGNORE_FILE_NAME
        resolved = candidate.resolve()
        if resolved in seen:
            continue
        seen.add(resolved)
        if candidate.is_file():
            ignored |= load_ignore_file(candidate)
    return ignored


def _fail(message: str) -> int:
    """Print a usage/configuration error and return its exit code."""
    print(f"env-drift: error: {message}", file=sys.stderr)
    return EXIT_USAGE


def run(args: argparse.Namespace) -> int:
    """Execute a run from already parsed arguments and return the exit code."""
    example_path = Path(args.example)
    src_path = Path(args.src)

    if not example_path.is_file():
        return _fail(f"example file not found: {example_path}")
    if not src_path.exists():
        return _fail(f"source path not found: {src_path}")

    try:
        env_file = parse_env_file(example_path)
    except (OSError, UnicodeDecodeError) as exc:
        return _fail(f"cannot read {example_path}: {exc}")

    try:
        ignored_vars = collect_ignored_vars(args.ignore_vars, src_path)
    except (OSError, UnicodeDecodeError) as exc:
        return _fail(f"cannot read {IGNORE_FILE_NAME}: {exc}")

    unused_is_error = args.strict or not args.allow_unused

    scan = scan_path(src_path, ignore_globs=args.ignore)
    report = compare(env_file, scan.usages, ignored_vars)
    exit_code = EXIT_DRIFT if report.has_drift(unused_is_error=unused_is_error) else EXIT_OK

    info = RunInfo(
        example=str(args.example),
        src=str(args.src),
        files_scanned=scan.files_scanned,
        files_skipped=scan.files_skipped,
        unused_is_error=unused_is_error,
    )
    if args.format == "json":
        output = render_json(report, info, exit_code=exit_code)
    else:
        output = render_text(report, info, use_color=should_use_color(sys.stdout))
    sys.stdout.write(output)
    return exit_code


def main(argv: Sequence[str] | None = None) -> int:
    """Program entry point.

    Args:
        argv: Arguments without the program name; defaults to ``sys.argv[1:]``.

    Returns:
        The process exit code (0 in sync, 1 drift, 2 usage error).
    """
    parser = build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:  # argparse exits for --help, --version and bad usage
        code = exc.code
        if code is None:
            return EXIT_OK
        return code if isinstance(code, int) else EXIT_USAGE
    return run(args)
