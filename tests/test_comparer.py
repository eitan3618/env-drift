"""Tests for env_drift.comparer."""

import tempfile
import unittest
from pathlib import Path

from env_drift.comparer import (
    DriftReport,
    compare,
    load_ignore_file,
    parse_ignore_file_text,
    parse_var_list,
)
from env_drift.env_parser import parse_env_text
from env_drift.scanner import EnvUsage


def usage(name: str, path: str = "a.js", line: int = 1) -> EnvUsage:
    return EnvUsage(name=name, path=path, line=line)


class CompareTests(unittest.TestCase):
    def test_in_sync(self) -> None:
        report = compare(parse_env_text("A=1\nB=2\n"), [usage("A"), usage("B")])
        self.assertEqual((report.missing, report.unused, report.duplicates), ({}, {}, {}))
        self.assertFalse(report.has_drift())

    def test_missing_groups_all_references_sorted(self) -> None:
        usages = [usage("B", "z.js", 9), usage("A", "m.js", 3), usage("A", "a.js", 5)]
        report = compare(parse_env_text(""), usages)
        self.assertEqual(list(report.missing), ["A", "B"])
        self.assertEqual([u.reference for u in report.missing["A"]], ["a.js:5", "m.js:3"])

    def test_unused_keeps_template_order_and_first_line(self) -> None:
        report = compare(parse_env_text("Z=1\nA=2\nZ=3\n"), [])
        self.assertEqual(list(report.unused.items()), [("Z", 1), ("A", 2)])

    def test_duplicates(self) -> None:
        report = compare(parse_env_text("A=1\nA=2\nB=3\n"), [usage("A"), usage("B")])
        self.assertEqual(report.duplicates, {"A": [1, 2]})
        self.assertTrue(report.has_drift())

    def test_ignored_vars_are_removed_from_every_category(self) -> None:
        env_file = parse_env_text("DEFINED=1\nDEFINED=2\nSTALE=3\n")
        report = compare(
            env_file,
            [usage("NODE_ENV"), usage("CI")],
            ignore_vars=["NODE_ENV", "DEFINED", "STALE"],
        )
        self.assertEqual(list(report.missing), ["CI"])
        self.assertEqual((report.unused, report.duplicates), ({}, {}))

    def test_variable_used_and_defined_is_neither_missing_nor_unused(self) -> None:
        report = compare(parse_env_text("A=1"), [usage("A"), usage("A", line=2)])
        self.assertFalse(report.has_drift())

    def test_comparison_is_case_sensitive(self) -> None:
        report = compare(parse_env_text("api_url=1"), [usage("API_URL")])
        self.assertEqual(list(report.missing), ["API_URL"])
        self.assertEqual(list(report.unused), ["api_url"])


class IssueCountTests(unittest.TestCase):
    def test_unused_only_counts_when_it_is_an_error(self) -> None:
        report = DriftReport(unused={"A": 1})
        self.assertEqual(report.issue_count(), 1)
        self.assertEqual(report.issue_count(unused_is_error=False), 0)
        self.assertFalse(report.has_drift(unused_is_error=False))

    def test_missing_and_duplicates_always_count(self) -> None:
        report = DriftReport(missing={"A": [usage("A")]}, duplicates={"B": [1, 2]})
        self.assertEqual(report.issue_count(unused_is_error=False), 2)


class IgnoreListTests(unittest.TestCase):
    def test_parse_var_list(self) -> None:
        self.assertEqual(
            parse_var_list(["A,B", " C , ,D", "", "E F"]), {"A", "B", "C", "D", "E", "F"}
        )

    def test_parse_ignore_file_text(self) -> None:
        text = "# header\nNODE_ENV\n\n  CI  # set by the runner\n#COMMENTED\nTZ\n"
        self.assertEqual(parse_ignore_file_text(text), {"NODE_ENV", "CI", "TZ"})

    def test_load_ignore_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / ".envdriftignore"
            path.write_text("A\nB # why\n", encoding="utf-8")
            self.assertEqual(load_ignore_file(path), {"A", "B"})

    def test_load_missing_ignore_file_raises(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(OSError):
                load_ignore_file(Path(tmp) / ".envdriftignore")


if __name__ == "__main__":
    unittest.main()
