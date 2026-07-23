from __future__ import annotations

import pytest

from axiom_corpus.corpus.japanese_dates import (
    JapaneseDateError,
    japanese_number,
    normalize_era_year_in_law_number,
    normalize_japanese_date,
)


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("二十九", 29),
        ("四十", 40),
        ("百九十五", 195),
        ("二〇一七", 2017),
        ("２９", 29),
        ("元", 1),
    ],
)
def test_japanese_number_variants(source, expected):
    assert japanese_number(source) == expected


def test_heisei_year_preserves_year_precision():
    value = normalize_japanese_date("平成27年")
    assert value.era == "heisei"
    assert value.era_year == 27
    assert value.precision == "year"
    assert value.iso_date is None
    assert value.normalized_start.isoformat() == "2015-01-01"
    assert value.normalized_end.isoformat() == "2015-12-31"


def test_april_2017_start_date():
    value = normalize_japanese_date("平成二十九年四月一日")
    assert value.iso_date is not None
    assert value.iso_date.isoformat() == "2017-04-01"
    assert value.original == "平成二十九年四月一日"


def test_japanese_fiscal_year_is_closed_interval():
    value = normalize_japanese_date("平成29年度")
    assert value.period_kind == "fiscal_year"
    assert value.normalized_start.isoformat() == "2017-04-01"
    assert value.normalized_end.isoformat() == "2018-03-31"


def test_heisei_reiwa_transition_dates():
    assert normalize_japanese_date("平成31年4月30日").iso_date.isoformat() == "2019-04-30"
    assert normalize_japanese_date("令和元年5月1日").iso_date.isoformat() == "2019-05-01"


@pytest.mark.parametrize("source", ["令和元年4月30日", "平成31年5月1日"])
def test_cross_era_dates_fail_closed(source):
    with pytest.raises(JapaneseDateError, match="outside"):
        normalize_japanese_date(source)


def test_law_number_era_year_is_normalized_without_rewriting_literal():
    value = normalize_era_year_in_law_number("昭和四十年法律第三十三号")
    assert value is not None
    assert value.original == "昭和四十年"
    assert value.normalized_start.isoformat() == "1965-01-01"


def test_pre_gregorian_date_requires_verified_conversion():
    with pytest.raises(JapaneseDateError, match="predates"):
        normalize_japanese_date("明治元年")


@pytest.mark.parametrize(
    "source,message",
    [
        ("", "unsupported"),
        ("令和一年十三月", "invalid month"),
        ("令和一年二月三十日", "invalid date"),
    ],
)
def test_invalid_japanese_dates_fail_closed(source, message):
    with pytest.raises(JapaneseDateError, match=message):
        normalize_japanese_date(source)


def test_month_precision_and_missing_law_year_prefix():
    value = normalize_japanese_date("平成二十九年四月")
    assert value.precision == "month"
    assert value.normalized_start.isoformat() == "2017-04-01"
    assert value.normalized_end.isoformat() == "2017-04-30"
    assert normalize_era_year_in_law_number("法律第三十三号") is None


@pytest.mark.parametrize("source", ["", "甲"])
def test_invalid_japanese_numerals_fail_closed(source):
    with pytest.raises(JapaneseDateError):
        japanese_number(source)


def test_zero_is_a_valid_standalone_japanese_numeral():
    assert japanese_number("零") == 0
