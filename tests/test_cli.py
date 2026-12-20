"""End-to-end tests for the env-drift command line interface."""

import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Optional

from env_drift import __version__
from env_drift.cli import main
from env_drift.comparer import DriftReport
from env_drift.reporter import RunInfo, render_text, should_use_color
from env_drift.scanner import EnvUsage

SRC_DIR = Path(__file__).resolve().parent.parent / "src"


class FakeTTY(io.StringIO):
    def isatty(self) -> bool:
        return True


class CliTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)

    def write(self, relative: str, content: str) -> Path:
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        return path

    def cli(self, *argv: str, cwd: Optional[Path] = None) -> tuple:
        """Run main() in-process from ``cwd`` (default: the temp project)."""
        out, err = io.StringIO(), io.StringIO()
        previous = os.getcwd()
        os.chdir(cwd or self.root)
        try:
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = main(list(argv))
        finally:
            os.chdir(previous)
        return code, out.getvalue(), err.getvalue()


class ExitCodeTests(CliTestCase):
    def test_in_sync_exits_zero(self) -> None:
        self.write(".env.example", "A=1\nB=\n")
        self.write("app.js", "process.env.A; process.env.B;\n")
        code, out, err = self.cli()
        self.assertEqual(code, 0)
        self.assertIn("OK: no drift detected", out)
        self.assertEqual(err, "")

    def test_missing_variable_exits_one_with_file_and_line(self) -> None:
        self.write(".env.example", "A=1\n")
        self.write("app.js", "process.env.A;\nconst s = process.env.SECRET;\n")
        code, out, _ = self.cli()
        self.assertEqual(code, 1)
        self.assertIn("[MISSING]", out)
        self.assertIn("SECRET", out)
        self.assertIn("app.js:2", out)
        self.assertIn("FAIL: drift detected (1 missing)", out)

    def test_unused_variable_fails_by_default(self) -> None:
        self.write(".env.example", "A=1\nSTALE=2\n")
        self.write("app.js", "process.env.A\n")
        code, out, _ = self.cli()
        self.assertEqual(code, 1)
        self.assertIn("[UNUSED]", out)
        self.assertIn("STALE", out)
        self.assertIn(".env.example:2", out)

    def test_strict_fails_on_unused(self) -> None:
        self.write(".env.example", "A=1\nSTALE=2\n")
        self.write("app.js", "process.env.A\n")
        self.assertEqual(self.cli("--strict")[0], 1)

    def test_allow_unused_downgrades_to_warning(self) -> None:
        self.write(".env.example", "A=1\nSTALE=2\n")
        self.write("app.js", "process.env.A\n")
        code, out, _ = self.cli("--allow-unused")
        self.assertEqual(code, 0)
        self.assertIn("[UNUSED]", out)
        self.assertIn("(warning)", out)
        self.assertIn("OK: no drift detected (1 unused variable reported as warning)", out)

    def test_allow_unused_does_not_hide_missing_or_duplicates(self) -> None:
        self.write(".env.example", "A=1\nA=2\nSTALE=3\n")
        self.write("app.js", "process.env.A; process.env.NEW\n")
        code, out, _ = self.cli("--allow-unused")
        self.assertEqual(code, 1)
        self.assertIn("[MISSING]", out)
        self.assertIn("[DUPLICATE]", out)
        self.assertIn("FAIL: drift detected (1 missing, 1 duplicate)", out)

    def test_duplicates_exit_one_and_list_lines(self) -> None:
        self.write(".env.example", "A=1\nB=2\nA=3\n")
        self.write("app.js", "process.env.A; process.env.B\n")
        code, out, _ = self.cli()
        self.assertEqual(code, 1)
        self.assertIn("[DUPLICATE]", out)
        self.assertIn("A  (lines 1, 3)", out)

    def test_strict_and_allow_unused_are_mutually_exclusive(self) -> None:
        self.write(".env.example", "A=1\n")
        code, out, err = self.cli("--strict", "--allow-unused")
        self.assertEqual(code, 2)
        self.assertIn("not allowed with", err)
        self.assertEqual(out, "")


class UsageErrorTests(CliTestCase):
    def test_missing_example_file_exits_two(self) -> None:
        code, out, err = self.cli()
        self.assertEqual(code, 2)
        self.assertIn("example file not found: .env.example", err)
        self.assertEqual(out, "")

    def test_custom_missing_example_file_exits_two(self) -> None:
        code, _, err = self.cli("--example", "config/nope.env")
        self.assertEqual(code, 2)
        self.assertIn("config/nope.env", err.replace("\\", "/"))

    def test_example_that_is_a_directory_exits_two(self) -> None:
        (self.root / ".env.example").mkdir()
        self.assertEqual(self.cli()[0], 2)

    def test_example_with_invalid_utf8_exits_two(self) -> None:
        (self.root / ".env.example").write_bytes(b"A=\xff\xfe\n")
        code, _, err = self.cli()
        self.assertEqual(code, 2)
        self.assertIn("cannot read", err)

    def test_missing_src_exits_two(self) -> None:
        self.write(".env.example", "A=1\n")
        code, _, err = self.cli("--src", "does-not-exist")
        self.assertEqual(code, 2)
        self.assertIn("source path not found", err)

    def test_unknown_flag_exits_two(self) -> None:
        self.assertEqual(self.cli("--nope")[0], 2)

    def test_invalid_format_exits_two(self) -> None:
        self.write(".env.example", "A=1\n")
        self.assertEqual(self.cli("--format", "xml")[0], 2)

    def test_version(self) -> None:
        code, out, _ = self.cli("--version")
        self.assertEqual(code, 0)
        self.assertEqual(out.strip(), f"env-drift {__version__}")

    def test_help_exits_zero(self) -> None:
        code, out, _ = self.cli("--help")
        self.assertEqual(code, 0)
        self.assertIn("--allow-unused", out)


class JsonOutputTests(CliTestCase):
    def test_json_is_valid_and_complete(self) -> None:
        self.write(".env.example", "A=1\nA=2\nSTALE=3\n")
        self.write("src/app.ts", "const a = import.meta.env.A;\nconst b = process.env.NEW;\n")
        code, out, _ = self.cli("--format", "json", "--src", "src", "--example", ".env.example")
        payload = json.loads(out)
        self.assertEqual(code, 1)
        self.assertEqual(payload["exit_code"], 1)
        self.assertTrue(payload["drift"])
        self.assertEqual(payload["version"], __version__)
        self.assertEqual(payload["summary"]["missing"], 1)
        self.assertEqual(payload["summary"]["unused"], 1)
        self.assertEqual(payload["summary"]["duplicates"], 1)
        self.assertEqual(payload["summary"]["files_scanned"], 1)
        self.assertEqual(
            payload["missing"],
            [{"name": "NEW", "references": [{"file": "app.ts", "line": 2}]}],
        )
        self.assertEqual(payload["unused"], [{"name": "STALE", "line": 3}])
        self.assertEqual(payload["duplicates"], [{"name": "A", "lines": [1, 2]}])

    def test_json_when_in_sync(self) -> None:
        self.write(".env.example", "A=1\n")
        self.write("app.js", "process.env.A\n")
        code, out, _ = self.cli("--format", "json")
        payload = json.loads(out)
        self.assertEqual(code, 0)
        self.assertFalse(payload["drift"])
        self.assertEqual(
            (payload["missing"], payload["unused"], payload["duplicates"]), ([], [], [])
        )

    def test_json_with_allow_unused_exits_zero(self) -> None:
        self.write(".env.example", "STALE=1\n")
        self.write("app.js", "// nothing\n")
        code, out, _ = self.cli("--format", "json", "--allow-unused")
        payload = json.loads(out)
        self.assertEqual(code, 0)
        self.assertFalse(payload["unused_is_error"])
        self.assertEqual(payload["summary"]["unused"], 1)

    def test_json_never_contains_ansi_codes(self) -> None:
        self.write(".env.example", "A=1\n")
        self.assertNotIn("\x1b", self.cli("--format", "json")[1])


class IgnoreTests(CliTestCase):
    def test_ignore_vars_comma_separated_and_repeated(self) -> None:
        self.write(".env.example", "A=1\n")
        self.write(
            "app.js", "process.env.A; process.env.NODE_ENV; process.env.CI; process.env.TZ\n"
        )
        self.assertEqual(self.cli("--ignore-vars", "NODE_ENV,CI", "--ignore-vars", "TZ")[0], 0)
        self.assertEqual(self.cli("--ignore-vars", "NODE_ENV,CI")[0], 1)

    def test_ignored_var_is_also_skipped_when_unused(self) -> None:
        self.write(".env.example", "A=1\nLEGACY=2\n")
        self.write("app.js", "process.env.A\n")
        self.assertEqual(self.cli("--ignore-vars", "LEGACY")[0], 0)

    def test_envdriftignore_in_current_directory(self) -> None:
        self.write(".env.example", "A=1\n")
        self.write("app.js", "process.env.A; process.env.NODE_ENV; process.env.CI\n")
        self.write(".envdriftignore", "# runtime vars\nNODE_ENV\nCI  # set by the runner\n")
        self.assertEqual(self.cli()[0], 0)

    def test_envdriftignore_in_src_directory(self) -> None:
        self.write(".env.example", "A=1\n")
        self.write("app/main.py", 'import os\nos.getenv("A"); os.environ["TZ"]\n')
        self.write("app/.envdriftignore", "TZ\n")
        elsewhere = Path(tempfile.mkdtemp(dir=self.root))
        code, _, _ = self.cli(
            "--example",
            str(self.root / ".env.example"),
            "--src",
            str(self.root / "app"),
            cwd=elsewhere,
        )
        self.assertEqual(code, 0)

    def test_ignore_glob_skips_files(self) -> None:
        self.write(".env.example", "A=1\n")
        self.write("src/app.js", "process.env.A\n")
        self.write("scripts/tool.js", "process.env.SCRIPT_ONLY\n")
        self.assertEqual(self.cli()[0], 1)
        self.assertEqual(self.cli("--ignore", "scripts")[0], 0)

    def test_default_ignored_directories_are_skipped(self) -> None:
        self.write(".env.example", "A=1\n")
        self.write("app.js", "process.env.A\n")
        for directory in (
            "node_modules/dep",
            ".git",
            ".venv",
            "venv",
            "dist",
            "build",
            ".next",
            "coverage",
        ):
            self.write(f"{directory}/x.js", "process.env.HIDDEN\n")
        self.write("__pycache__/x.py", 'os.getenv("HIDDEN")\n')
        self.assertEqual(self.cli()[0], 0)


class TemplateParsingThroughCliTests(CliTestCase):
    def test_export_quotes_and_inline_comments(self) -> None:
        self.write(
            ".env.example",
            "# Database\n"
            'export DB_URL="postgres://u:p@h/db#frag" # connection\n'
            "API_KEY='abc # def'  # secret\n"
            "EMPTY=\n"
            "PLAIN=value # note\n",
        )
        self.write(
            "app.js",
            "process.env.DB_URL; process.env['API_KEY'];\n"
            'process.env["EMPTY"]; process.env.PLAIN\n',
        )
        self.assertEqual(self.cli()[0], 0)

    def test_python_and_vite_sources(self) -> None:
        self.write(".env.example", "PY_VAR=\nVITE_API=\n")
        self.write("server.py", 'import os\nvalue = os.environ.get("PY_VAR")\n')
        self.write("web/main.tsx", "const api = import.meta.env.VITE_API;\n")
        self.assertEqual(self.cli()[0], 0)

    def test_custom_example_and_src(self) -> None:
        self.write("config/env.template", "A=1\n")
        self.write("backend/app.py", 'import os\nos.getenv("A")\n')
        self.write("elsewhere/other.py", 'import os\nos.getenv("NOT_SCANNED")\n')
        code, _, _ = self.cli("--example", "config/env.template", "--src", "backend")
        self.assertEqual(code, 0)

    def test_multiline_block_comments_do_not_count_as_usage(self) -> None:
        self.write(".env.example", "A=1\n")
        self.write("app.ts", "process.env.A;\n/*\n  process.env.OLD_KEY\n*/\n")
        self.assertEqual(self.cli()[0], 0)

    def test_comments_in_source_do_not_count_as_usage(self) -> None:
        self.write(".env.example", "A=1\n")
        self.write("app.js", "process.env.A\n// process.env.COMMENTED\n")
        self.assertEqual(self.cli()[0], 0)


class ColorTests(unittest.TestCase):
    def setUp(self) -> None:
        self.report = DriftReport(missing={"A": [EnvUsage("A", "a.js", 1)]})
        self.info = RunInfo(example=".env.example", src=".")

    def test_color_only_for_a_tty(self) -> None:
        self.assertTrue(should_use_color(FakeTTY(), {}))
        self.assertFalse(should_use_color(io.StringIO(), {}))

    def test_no_color_and_dumb_terminal_disable_color(self) -> None:
        self.assertFalse(should_use_color(FakeTTY(), {"NO_COLOR": "1"}))
        self.assertFalse(should_use_color(FakeTTY(), {"TERM": "dumb"}))

    def test_empty_no_color_is_ignored(self) -> None:
        self.assertTrue(should_use_color(FakeTTY(), {"NO_COLOR": ""}))

    def test_render_text_with_and_without_color(self) -> None:
        self.assertIn("\x1b[", render_text(self.report, self.info, use_color=True))
        plain = render_text(self.report, self.info, use_color=False)
        self.assertNotIn("\x1b", plain)
        plain.encode("ascii")  # output must be safe for any console encoding

    def test_references_are_capped_in_text_output(self) -> None:
        usages = [EnvUsage("A", "a.js", line) for line in range(1, 9)]
        text = render_text(DriftReport(missing={"A": usages}), self.info)
        self.assertIn("a.js:5", text)
        self.assertNotIn("a.js:6", text)
        self.assertIn("... and 3 more", text)

    def test_cli_does_not_color_captured_output(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / ".env.example").write_text("A=1\n", encoding="utf-8")
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                main(["--example", str(Path(tmp) / ".env.example"), "--src", tmp])
        self.assertNotIn("\x1b", out.getvalue())


class SubprocessTests(CliTestCase):
    def run_module(self, *argv: str) -> subprocess.CompletedProcess:
        env = dict(os.environ, PYTHONPATH=str(SRC_DIR), NO_COLOR="1")
        return subprocess.run(
            [sys.executable, "-m", "env_drift", *argv],
            cwd=self.root,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )

    def test_python_dash_m_version(self) -> None:
        result = self.run_module("--version")
        self.assertEqual(result.returncode, 0)
        self.assertIn(__version__, result.stdout)

    def test_python_dash_m_propagates_exit_codes(self) -> None:
        self.assertEqual(self.run_module().returncode, 2)
        self.write(".env.example", "A=1\n")
        self.write("app.js", "process.env.B\n")
        result = self.run_module("--format", "json")
        self.assertEqual(result.returncode, 1)
        self.assertEqual(json.loads(result.stdout)["exit_code"], 1)


if __name__ == "__main__":
    unittest.main()
