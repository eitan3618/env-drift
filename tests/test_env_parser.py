"""Tests for env_drift.env_parser."""

import tempfile
import unittest
from pathlib import Path

from env_drift.env_parser import parse_env_file, parse_env_text


def keys(text: str) -> list:
    return [entry.key for entry in parse_env_text(text).entries]


def values(text: str) -> dict:
    return {entry.key: entry.value for entry in parse_env_text(text).entries}


class AssignmentTests(unittest.TestCase):
    def test_plain_assignments_keep_line_numbers(self) -> None:
        parsed = parse_env_text("A=1\nB=\nC=hello world\n")
        self.assertEqual(
            [(e.key, e.value, e.line) for e in parsed.entries],
            [("A", "1", 1), ("B", "", 2), ("C", "hello world", 3)],
        )

    def test_export_prefix(self) -> None:
        parsed = parse_env_text("export A=1\nexport   B=two\n")
        self.assertEqual([(e.key, e.value) for e in parsed.entries], [("A", "1"), ("B", "two")])

    def test_blank_lines_and_comments_are_ignored(self) -> None:
        parsed = parse_env_text("# comment\n\n   \n  # indented\nA=1\n#B=2\n")
        self.assertEqual([(e.key, e.line) for e in parsed.entries], [("A", 5)])

    def test_spaces_around_equals_and_indentation(self) -> None:
        self.assertEqual(values("  A = 1\n\tB=2"), {"A": "1", "B": "2"})

    def test_invalid_lines_are_ignored(self) -> None:
        self.assertEqual(keys("not a pair\n1BAD=x\nA-B=y\n=novalue\nGOOD=1\n"), ["GOOD"])

    def test_crlf_and_cr_line_endings(self) -> None:
        parsed = parse_env_text("A=1\r\nB=2\rC=3\r\n")
        self.assertEqual(
            [(e.key, e.value, e.line) for e in parsed.entries][1:], [("B", "2", 2), ("C", "3", 3)]
        )

    def test_empty_text(self) -> None:
        self.assertEqual(parse_env_text("").entries, [])


class InlineCommentAndQuoteTests(unittest.TestCase):
    def test_inline_comment_is_stripped(self) -> None:
        self.assertEqual(values("A=value # note"), {"A": "value"})

    def test_hash_without_leading_space_is_part_of_value(self) -> None:
        self.assertEqual(values("A=abc#def"), {"A": "abc#def"})

    def test_value_that_is_only_a_comment(self) -> None:
        self.assertEqual(values("A= # nothing here"), {"A": ""})

    def test_double_quoted_value_with_hash_and_trailing_comment(self) -> None:
        self.assertEqual(values('A="va # lue" # trailing'), {"A": "va # lue"})

    def test_single_quoted_value_with_equals(self) -> None:
        self.assertEqual(values("A='x = y'  # c"), {"A": "x = y"})

    def test_empty_quoted_value(self) -> None:
        self.assertEqual(values("A=\"\"\nB=''"), {"A": "", "B": ""})

    def test_escaped_quote_inside_double_quotes(self) -> None:
        parsed = values('A="say \\"hi\\" # x"\nB=2')
        self.assertEqual(parsed, {"A": 'say \\"hi\\" # x', "B": "2"})

    def test_key_like_text_inside_quotes_is_not_a_key(self) -> None:
        self.assertEqual(keys('A="B=2"\nC=3'), ["A", "C"])

    def test_multiline_quoted_value_does_not_leak_keys(self) -> None:
        parsed = parse_env_text('KEY="line1\nINNER=oops\nline3"\nAFTER=1\n')
        self.assertEqual([(e.key, e.line) for e in parsed.entries], [("KEY", 1), ("AFTER", 4)])
        self.assertEqual(parsed.entries[0].value, "line1\nINNER=oops\nline3")

    def test_unterminated_quote_does_not_swallow_the_file(self) -> None:
        self.assertEqual(keys('A="oops\nB=2\n'), ["A", "B"])


class ExportPrefixTests(unittest.TestCase):
    def test_export_with_multiple_spaces_and_tabs(self) -> None:
        parsed = parse_env_text('export    A=1\nexport\tB="two words"\n  export   C= 3 # x\n')
        self.assertEqual(
            [(e.key, e.value, e.line) for e in parsed.entries],
            [("A", "1", 1), ("B", "two words", 2), ("C", "3", 3)],
        )

    def test_export_is_only_a_prefix_when_followed_by_whitespace(self) -> None:
        self.assertEqual(keys("exportA=1\nexport_B=2\nexport   C=3"), ["exportA", "export_B", "C"])


class EscapedBackslashTests(unittest.TestCase):
    def test_escaped_backslash_before_closing_double_quote(self) -> None:
        # File content: A="C:\\dir\\"  (each backslash pair is an escaped backslash)
        parsed = values(r'A="C:\\dir\\"' + "\nB=2\n")
        self.assertEqual(parsed, {"A": r"C:\\dir\\", "B": "2"})

    def test_odd_number_of_backslashes_escapes_the_quote(self) -> None:
        # File content: A="x\\\"y"  -> escaped backslash, escaped quote, then y
        parsed = values(r'A="x\\\"y"' + "\nB=2")
        self.assertEqual(parsed, {"A": r"x\\\"y", "B": "2"})

    def test_escaped_backslash_before_closing_quote_on_a_later_line(self) -> None:
        text = 'A="line1\n' + r'end\\"' + "\nB=2\n"
        parsed = parse_env_text(text)
        self.assertEqual([(e.key, e.line) for e in parsed.entries], [("A", 1), ("B", 3)])
        self.assertEqual(parsed.entries[0].value, "line1\n" + r"end\\")

    def test_backslash_is_literal_inside_single_quotes(self) -> None:
        self.assertEqual(values(r"A='a\'" + "\nB=2"), {"A": "a\\", "B": "2"})

    def test_trailing_comment_after_escaped_backslash(self) -> None:
        self.assertEqual(values(r'A="p\\" # note' + "\nB=2"), {"A": "p\\\\", "B": "2"})


class UnterminatedQuoteFallbackTests(unittest.TestCase):
    def test_unterminated_quote_falls_back_to_an_unquoted_value(self) -> None:
        # The quote character stays in the value; only this line is affected.
        self.assertEqual(values('A="oops # c\nB=2\nC=3\n'), {"A": '"oops', "B": "2", "C": "3"})

    def test_unterminated_quote_on_the_last_line(self) -> None:
        self.assertEqual(values("A=1\nB='oops"), {"A": "1", "B": "'oops"})

    def test_unterminated_quote_never_consumes_following_lines(self) -> None:
        parsed = parse_env_text('A="oops\nB=2\nC=3\n')
        self.assertEqual([(e.key, e.line) for e in parsed.entries], [("A", 1), ("B", 2), ("C", 3)])

    def test_a_quote_closed_much_later_is_still_a_multiline_value(self) -> None:
        # Documented trade-off: a later closing quote makes the value multi-line.
        parsed = parse_env_text('A="start\nB=2\nend"\nC=3\n')
        self.assertEqual([(e.key, e.line) for e in parsed.entries], [("A", 1), ("C", 4)])


class DuplicateTests(unittest.TestCase):
    def test_duplicates_report_every_line(self) -> None:
        parsed = parse_env_text("A=1\nB=2\nA=3\nexport A=4\n")
        self.assertEqual(parsed.duplicates(), {"A": [1, 3, 4]})

    def test_no_duplicates(self) -> None:
        self.assertEqual(parse_env_text("A=1\nB=2\n").duplicates(), {})

    def test_commented_out_duplicate_is_not_a_duplicate(self) -> None:
        self.assertEqual(parse_env_text("A=1\n# A=2\n").duplicates(), {})

    def test_first_lines_keeps_first_definition_in_file_order(self) -> None:
        parsed = parse_env_text("B=1\nA=2\nB=3\n")
        self.assertEqual(list(parsed.first_lines().items()), [("B", 1), ("A", 2)])


class ParseFileTests(unittest.TestCase):
    def test_reads_file_and_strips_utf8_bom(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / ".env.example"
            path.write_bytes(b"\xef\xbb\xbfA=1\nB=2\n")
            self.assertEqual([e.key for e in parse_env_file(path).entries], ["A", "B"])

    def test_missing_file_raises(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(FileNotFoundError):
                parse_env_file(Path(tmp) / "nope")


if __name__ == "__main__":
    unittest.main()
