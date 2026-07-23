"""Normalize Japanese era dates while preserving their source representation."""

from __future__ import annotations

import calendar
import re
import unicodedata
from dataclasses import dataclass
from datetime import date
from typing import Any


class JapaneseDateError(ValueError):
    """Raised when a Japanese era date cannot be normalized safely."""


@dataclass(frozen=True)
class JapaneseEra:
    """One modern Japanese era and its exact Gregorian boundaries."""

    kanji: str
    romanized: str
    start: date
    end: date | None


@dataclass(frozen=True)
class NormalizedJapaneseDate:
    """A lossless source date plus its normalized Gregorian interval."""

    original: str
    calendar: str
    era: str
    era_year: int
    precision: str
    period_kind: str
    normalized_start: date
    normalized_end: date
    iso_date: date | None = None
    conversion_provenance: str = "Japanese era boundary table; Gregorian dates"

    def to_mapping(self) -> dict[str, Any]:
        """Return JSON-serializable corpus metadata."""

        return {
            "original": self.original,
            "calendar": self.calendar,
            "era": self.era,
            "era_year": self.era_year,
            "precision": self.precision,
            "period_kind": self.period_kind,
            "iso_date": self.iso_date.isoformat() if self.iso_date else None,
            "normalized_start": self.normalized_start.isoformat(),
            "normalized_end": self.normalized_end.isoformat(),
            "conversion_provenance": self.conversion_provenance,
        }


_ERAS = (
    JapaneseEra("明治", "meiji", date(1868, 10, 23), date(1912, 7, 29)),
    JapaneseEra("大正", "taisho", date(1912, 7, 30), date(1926, 12, 24)),
    JapaneseEra("昭和", "showa", date(1926, 12, 25), date(1989, 1, 7)),
    JapaneseEra("平成", "heisei", date(1989, 1, 8), date(2019, 4, 30)),
    JapaneseEra("令和", "reiwa", date(2019, 5, 1), None),
)
_ERAS_BY_KANJI = {era.kanji: era for era in _ERAS}
_DATE_RE = re.compile(
    r"^(?P<era>明治|大正|昭和|平成|令和)"
    r"(?P<year>元|[0-9〇零一二三四五六七八九十百千]+)年"
    r"(?:(?P<month>[0-9〇零一二三四五六七八九十]+)月)?"
    r"(?:(?P<day>[0-9〇零一二三四五六七八九十]+)日)?"
    r"(?P<fiscal>度)?$"
)
_LAW_YEAR_RE = re.compile(
    r"(?P<era>明治|大正|昭和|平成|令和)"
    r"(?P<year>元|[0-9〇零一二三四五六七八九十百千]+)年"
)
_KANJI_DIGITS = {
    "〇": 0,
    "零": 0,
    "一": 1,
    "二": 2,
    "三": 3,
    "四": 4,
    "五": 5,
    "六": 6,
    "七": 7,
    "八": 8,
    "九": 9,
}
_KANJI_UNITS = {"十": 10, "百": 100, "千": 1000}
_GREGORIAN_ADOPTION = date(1873, 1, 1)


def japanese_number(value: str) -> int:
    """Parse Arabic, full-width, or ordinary Japanese kanji numerals."""

    normalized = unicodedata.normalize("NFKC", value.strip())
    if not normalized:
        raise JapaneseDateError("empty Japanese numeral")
    if normalized == "元":
        return 1
    if normalized.isdecimal():
        return int(normalized)
    if all(character in _KANJI_DIGITS for character in normalized):
        return int("".join(str(_KANJI_DIGITS[character]) for character in normalized))

    total = 0
    pending_digit = 0
    for character in normalized:
        if character in _KANJI_DIGITS:
            pending_digit = _KANJI_DIGITS[character]
            continue
        unit = _KANJI_UNITS.get(character)
        if unit is None:
            raise JapaneseDateError(f"unsupported Japanese numeral: {value!r}")
        total += (pending_digit or 1) * unit
        pending_digit = 0
    total += pending_digit
    if total <= 0:
        raise JapaneseDateError(f"Japanese numeral must be positive: {value!r}")
    return total


def normalize_japanese_date(value: str) -> NormalizedJapaneseDate:
    """Normalize a Japanese era date or fiscal-year label.

    The literal source spelling remains in ``original``. Partial dates retain
    their precision and normalize to a closed interval rather than inventing a
    missing month or day.
    """

    original = value.strip()
    compact = re.sub(r"[\s\u3000]+", "", unicodedata.normalize("NFKC", original))
    match = _DATE_RE.fullmatch(compact)
    if not match:
        raise JapaneseDateError(f"unsupported Japanese era date: {value!r}")

    era = _ERAS_BY_KANJI[match.group("era")]
    era_year = japanese_number(match.group("year"))
    if era_year < 1:
        raise JapaneseDateError("era year must be positive")
    gregorian_year = era.start.year + era_year - 1
    month_text = match.group("month")
    day_text = match.group("day")
    fiscal = bool(match.group("fiscal"))

    if day_text and not month_text:
        raise JapaneseDateError("a day requires a month")
    if fiscal and (month_text or day_text):
        raise JapaneseDateError("年度 labels cannot also specify a month or day")

    if fiscal:
        start = date(gregorian_year, 4, 1)
        end = date(gregorian_year + 1, 3, 31)
        _validate_era_membership(start, era, original)
        return NormalizedJapaneseDate(
            original=original,
            calendar="japanese_era",
            era=era.romanized,
            era_year=era_year,
            precision="year",
            period_kind="fiscal_year",
            normalized_start=start,
            normalized_end=end,
        )

    if month_text is None:
        start = max(date(gregorian_year, 1, 1), era.start)
        end = date(gregorian_year, 12, 31)
        if era.end is not None:
            end = min(end, era.end)
        _validate_supported_interval(start, end, original)
        return NormalizedJapaneseDate(
            original=original,
            calendar="japanese_era",
            era=era.romanized,
            era_year=era_year,
            precision="year",
            period_kind="calendar_year",
            normalized_start=start,
            normalized_end=end,
        )

    month = japanese_number(month_text)
    if not 1 <= month <= 12:
        raise JapaneseDateError(f"invalid month in {value!r}")
    if day_text is None:
        start = date(gregorian_year, month, 1)
        end = date(gregorian_year, month, calendar.monthrange(gregorian_year, month)[1])
        start = max(start, era.start)
        if era.end is not None:
            end = min(end, era.end)
        _validate_supported_interval(start, end, original)
        return NormalizedJapaneseDate(
            original=original,
            calendar="japanese_era",
            era=era.romanized,
            era_year=era_year,
            precision="month",
            period_kind="calendar_month",
            normalized_start=start,
            normalized_end=end,
        )

    day = japanese_number(day_text)
    try:
        exact = date(gregorian_year, month, day)
    except ValueError as error:
        raise JapaneseDateError(f"invalid date {value!r}: {error}") from error
    _validate_era_membership(exact, era, original)
    _validate_supported_interval(exact, exact, original)
    return NormalizedJapaneseDate(
        original=original,
        calendar="japanese_era",
        era=era.romanized,
        era_year=era_year,
        precision="day",
        period_kind="date",
        normalized_start=exact,
        normalized_end=exact,
        iso_date=exact,
    )


def normalize_era_year_in_law_number(value: str) -> NormalizedJapaneseDate | None:
    """Normalize the era-year prefix of a Japanese law or amendment number."""

    match = _LAW_YEAR_RE.search(unicodedata.normalize("NFKC", value))
    if not match:
        return None
    return normalize_japanese_date(match.group(0))


def _validate_era_membership(value: date, era: JapaneseEra, original: str) -> None:
    if value < era.start or (era.end is not None and value > era.end):
        raise JapaneseDateError(f"{original!r} falls outside the {era.romanized} era")


def _validate_supported_interval(start: date, end: date, original: str) -> None:
    if end < start:
        raise JapaneseDateError(f"{original!r} has no valid dates inside its era")
    if start < _GREGORIAN_ADOPTION:
        raise JapaneseDateError(
            f"{original!r} predates Japan's Gregorian-calendar adoption; "
            "retain the literal and supply a verified conversion"
        )
