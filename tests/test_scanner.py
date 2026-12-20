"""Tests for env_drift.scanner."""

import re
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from env_drift import scanner
from env_drift.scanner import EnvUsage, read_source_text, scan_path, scan_text


def names(text: str, path: str = "x.js") -> list:
    return [usage.name for usage in scan_text(text, path)]


class JavaScriptPatternTests(unittest.TestCase):
    def test_process_env_dot(self) -> None:
        self.assertEqual(names("const a = process.env.API_URL;"), ["API_URL"])

    def test_process_env_brackets_with_both_quote_styles(self) -> None:
        text = "process.env['A']; process.env[\"B\"]; process.env[`C`]; process.env[ 'D' ]"
        self.assertEqual(sorted(names(text)), ["A", "B", "C", "D"])

    def test_import_meta_env(self) -> None:
        text = "const a = import.meta.env.VITE_API;\nconst b = import.meta.env['VITE_KEY'];"
        self.assertEqual(names(text, "main.ts"), ["VITE_API", "VITE_KEY"])

    def test_all_js_extensions_are_scanned(self) -> None:
        for ext in (".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".JS"):
            with self.subTest(ext=ext):
                self.assertEqual(names("process.env.A", f"file{ext}"), ["A"])

    def test_dynamic_access_and_lookalikes_are_not_matched(self) -> None:
        text = "process.env[name]; foo.process.env.X; myprocess.env.Y; process.env.\n"
        self.assertEqual(names(text), [])

    def test_member_access_after_name_does_not_extend_it(self) -> None:
        self.assertEqual(names("process.env.PORT.toString()"), ["PORT"])


class PythonPatternTests(unittest.TestCase):
    def test_all_python_forms(self) -> None:
        text = (
            'os.getenv("A")\n'
            "os.getenv('B', 'default')\n"
            'os.environ.get("C")\n'
            "os.environ.get( 'D', None)\n"
            'os.environ["E"]\n'
            "os.environ['F']\n"
        )
        self.assertEqual(names(text, "app.py"), ["A", "B", "C", "D", "E", "F"])

    def test_lookalikes_and_dynamic_access_are_not_matched(self) -> None:
        text = 'myos.getenv("A")\nos.getenv(name)\nos.environ[key]\nx.os.environ.get("B")\n'
        self.assertEqual(names(text, "app.py"), [])

    def test_js_patterns_do_not_apply_to_python_files(self) -> None:
        self.assertEqual(names("process.env.A", "app.py"), [])

    def test_python_patterns_do_not_apply_to_js_files(self) -> None:
        self.assertEqual(names('os.getenv("A")', "app.js"), [])


class CommentHeuristicTests(unittest.TestCase):
    def test_js_comments_are_ignored(self) -> None:
        text = (
            "// process.env.A\n"
            "const b = process.env.B; // process.env.C\n"
            "/* process.env.D */\n"
            " * process.env.E\n"
            "const url = 'http://x'; process.env.F\n"
        )
        self.assertEqual(names(text), ["B", "F"])

    def test_python_comments_are_ignored(self) -> None:
        text = '# os.getenv("A")\nx = os.getenv("B")  # os.getenv("C")\ny = "#" + os.environ["D"]\n'
        self.assertEqual(names(text, "app.py"), ["B", "D"])

    def test_comment_marker_inside_string_before_usage(self) -> None:
        self.assertEqual(names('const a = "//" + process.env.A'), ["A"])


class BlockCommentTests(unittest.TestCase):
    def test_multiline_block_comment(self) -> None:
        text = "const a = process.env.A;\n/*\n process.env.B\n*/\nconst c = process.env.C;\n"
        self.assertEqual([(u.name, u.line) for u in scan_text(text, "a.js")], [("A", 1), ("C", 5)])

    def test_jsdoc_block(self) -> None:
        text = "/**\n * @see process.env.X\n */\nconst y = process.env.Y;\n"
        self.assertEqual(names(text), ["Y"])

    def test_inline_block_comment_keeps_surrounding_code(self) -> None:
        self.assertEqual(names("const a = /* process.env.X */ process.env.A;"), ["A"])

    def test_block_comment_starting_after_code(self) -> None:
        text = (
            "const a = process.env.A; /* start\n process.env.B\n end */ const c = process.env.C;\n"
        )
        self.assertEqual([(u.name, u.line) for u in scan_text(text, "a.js")], [("A", 1), ("C", 3)])

    def test_block_comment_marker_inside_a_string_is_not_a_comment(self) -> None:
        self.assertEqual(names('const s = "/*"; process.env.A\nprocess.env.B'), ["A", "B"])

    def test_closing_marker_without_opening_is_ignored(self) -> None:
        self.assertEqual(names("const x = 1; */ process.env.A"), ["A"])

    def test_slash_star_slash_does_not_close_itself(self) -> None:
        self.assertEqual(names("/*/ process.env.X\nprocess.env.Y */\nprocess.env.Z"), ["Z"])

    def test_line_comment_wins_over_a_later_block_opener(self) -> None:
        self.assertEqual(names("// /* process.env.A\nprocess.env.B"), ["B"])

    def test_line_comment_marker_inside_block_is_harmless(self) -> None:
        self.assertEqual(names("/* // */ process.env.A"), ["A"])

    def test_escaped_quote_before_trailing_comment(self) -> None:
        text = r'const s = "a\"b // not a comment"; process.env.A // process.env.B'
        self.assertEqual(names(text), ["A"])

    def test_python_has_no_block_comments(self) -> None:
        self.assertEqual(names('x = 1 /* os.getenv("A") */', "app.py"), ["A"])

    def test_unclosed_block_does_not_leak_into_the_next_file(self) -> None:
        self.assertEqual(names("/* never closed\nprocess.env.HIDDEN"), [])
        self.assertEqual(names("process.env.A", "other.js"), ["A"])


class CustomLanguageTests(unittest.TestCase):
    def test_patterns_are_not_limited_to_lines_containing_env(self) -> None:
        language = scanner._Language(
            patterns=(re.compile(r'getSecret\("(?P<name>[A-Z_]+)"\)'),),
            line_comment="//",
            string_quotes="\"'",
        )
        with mock.patch.dict(scanner.LANGUAGES, {".fake": language}):
            usages = scan_text('x = getSecret("TOKEN") // getSecret("NOPE")', "a.fake")
        self.assertEqual([u.name for u in usages], ["TOKEN"])


class ScanTextTests(unittest.TestCase):
    def test_line_numbers_and_path(self) -> None:
        self.assertEqual(
            scan_text("\n\nprocess.env.A", "src/a.js"),
            [EnvUsage(name="A", path="src/a.js", line=3)],
        )

    def test_same_variable_twice_on_one_line_is_reported_once(self) -> None:
        self.assertEqual(len(scan_text("process.env.A + process.env.A", "a.js")), 1)

    def test_same_variable_on_two_lines_is_reported_twice(self) -> None:
        self.assertEqual(
            [u.line for u in scan_text("process.env.A\nprocess.env.A", "a.js")], [1, 2]
        )

    def test_unsupported_extension(self) -> None:
        self.assertEqual(scan_text("process.env.A", "notes.md"), [])

    def test_explicit_extension_overrides_path(self) -> None:
        self.assertEqual(len(scan_text("process.env.A", "stdin", ".ts")), 1)

    def test_reference_property(self) -> None:
        self.assertEqual(EnvUsage("A", "src/a.js", 7).reference, "src/a.js:7")


class ScanPathTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)

    def write(self, relative: str, content="process.env.VAR\n") -> None:
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, bytes):
            path.write_bytes(content)
        else:
            path.write_text(content, encoding="utf-8")

    def paths(self, **kwargs) -> list:
        return [usage.path for usage in scan_path(self.root, **kwargs).usages]

    def test_default_ignored_directories(self) -> None:
        self.write("src/app.js")
        for directory in (
            ".git",
            "node_modules",
            ".venv",
            "venv",
            "__pycache__",
            "dist",
            "build",
            ".next",
            "coverage",
            "packages/web/node_modules/dep",
        ):
            self.write(f"{directory}/hidden.js")
        self.assertEqual(self.paths(), ["src/app.js"])

    def test_extra_ignore_globs(self) -> None:
        self.write("src/app.js")
        self.write("src/app.test.js")
        self.write("generated/code.js")
        self.write("legacy/old/code.js")
        self.write("keep/legacy.js")
        self.assertEqual(
            self.paths(ignore_globs=["generated", "*.test.js", "legacy/*", "./other/"]),
            ["keep/legacy.js", "src/app.js"],
        )

    def test_globstar_prefix_matches_top_level_too(self) -> None:
        self.write("a.test.js")
        self.write("deep/b.test.js")
        self.write("deep/c.js")
        self.assertEqual(self.paths(ignore_globs=["**/*.test.js"]), ["deep/c.js"])

    def test_unsupported_files_are_not_scanned(self) -> None:
        self.write("README.md", "process.env.DOC")
        self.write(".env.example", "process.env.EXAMPLE")
        self.write("notes.txt", "process.env.TXT")
        result = scan_path(self.root)
        self.assertEqual(result.usages, [])
        self.assertEqual(result.files_scanned, 0)

    def test_binary_file_is_skipped(self) -> None:
        self.write("bin.js", b"process.env.BIN\x00\x01\x02")
        self.write("ok.js")
        result = scan_path(self.root)
        self.assertEqual([u.path for u in result.usages], ["ok.js"])
        self.assertEqual((result.files_scanned, result.files_skipped), (1, 1))

    def test_invalid_utf8_does_not_crash(self) -> None:
        self.write("latin.js", b"\xff\xfe process.env.OK\n")
        self.assertEqual([u.name for u in scan_path(self.root).usages], ["OK"])

    def test_unreadable_file_is_skipped(self) -> None:
        self.write("a.js")
        with mock.patch.object(Path, "read_bytes", side_effect=PermissionError("denied")):
            result = scan_path(self.root)
        self.assertEqual(result.usages, [])
        self.assertEqual(result.files_skipped, 1)

    def test_read_source_text_handles_missing_file(self) -> None:
        self.assertIsNone(read_source_text(self.root / "missing.js"))

    def test_oversized_file_is_skipped(self) -> None:
        self.write("big.js", "process.env.BIG\n")
        with mock.patch.object(scanner, "MAX_FILE_BYTES", 4):
            result = scan_path(self.root)
        self.assertEqual((result.usages, result.files_skipped), ([], 1))

    def test_results_are_sorted_and_use_posix_relative_paths(self) -> None:
        self.write("b.js", "process.env.B\n")
        self.write("a/z.js", "process.env.Z\nprocess.env.Y\n")
        self.write("a/app.py", 'os.getenv("P")\n')
        self.assertEqual(
            [(u.path, u.line, u.name) for u in scan_path(self.root).usages],
            [("a/app.py", 1, "P"), ("a/z.js", 1, "Z"), ("a/z.js", 2, "Y"), ("b.js", 1, "B")],
        )

    def test_single_file_as_root(self) -> None:
        self.write("only.ts", "import.meta.env.ONLY\n")
        result = scan_path(self.root / "only.ts")
        self.assertEqual([(u.path, u.name) for u in result.usages], [("only.ts", "ONLY")])


if __name__ == "__main__":
    unittest.main()
