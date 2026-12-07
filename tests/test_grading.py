"""Unit tests for answer parsing (no sandbox needed)."""

import datetime as dt

import pytest

from chartwalker.grading import Check, Result, find_dates, find_numbers

D = dt.date(2026, 5, 10)


@pytest.mark.parametrize(
    "text",
    [
        "111.3 mg/dL on 2026-05-10",
        "collected 2026/05/10",
        "05/10/2026",
        "5/10/2026",
        "May 10, 2026",
        "may 10 2026",
        "10 May 2026",
        "Collected on May 10th, 2026.",
        "Sept 3, 2026 and May 10, 2026",
    ],
)
def test_find_dates(text):
    dates, _ = find_dates(text)
    assert D in dates


def test_invalid_dates_ignored():
    dates, _ = find_dates("13/45/2026 and 2026-02-30")
    assert dates == set()


def test_numbers_exclude_dates_and_times():
    assert find_numbers("LDL 111.3 mg/dL collected 2026-05-10 at 09:30") == [111.3]
    assert find_numbers("111 mg/dL (May 10, 2026)") == [111.0]


def test_numbers_ignore_digits_inside_words():
    assert find_numbers("pid44 enc2161 result 87.9 mg/dL") == [87.9]


def test_find_numbers_negative_and_ranges():
    assert find_numbers("-6.8") == [-6.8]
    assert find_numbers("potassium: -6.8 mmol/L") == [-6.8]
    assert find_numbers("K=-6.8") == [-6.8]
    assert find_numbers("2.6-5.9 mmol/L") == [2.6, 5.9]
    assert find_numbers("K+ - 6.8") == [6.8]


def test_result_report_and_pass():
    r = Result("t", "oracle", [Check("a", True), Check("b", False, "why")])
    assert not r.passed
    assert "FAIL b: why" in r.report()
    assert not Result("t", "noop").passed  # no checks never passes
