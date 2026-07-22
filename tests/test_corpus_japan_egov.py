from __future__ import annotations

import json
from datetime import date

from axiom_corpus.corpus.artifacts import CorpusArtifactStore
from axiom_corpus.corpus.japan_egov import (
    EGOV_API_BASE,
    JapanEgovLaw,
    extract_japan_egov,
    parse_egov_snapshot,
    select_revision_dates,
)

LAW_ID = "340AC0000000033"


def _article(number: str, caption: str, sentence: str) -> dict:
    return {
        "tag": "Article",
        "attr": {"Num": number},
        "children": [
            {"tag": "ArticleCaption", "attr": {}, "children": [caption]},
            {"tag": "ArticleTitle", "attr": {}, "children": [f"第{number}条"]},
            {
                "tag": "Paragraph",
                "attr": {"Num": "1"},
                "children": [
                    {"tag": "ParagraphSentence", "attr": {}, "children": [sentence]}
                ],
            },
        ],
    }


def _snapshot(as_of: str) -> dict:
    return {
        "law_info": {
            "law_type": "Act",
            "law_id": LAW_ID,
            "law_num": "昭和四十年法律第三十三号",
            "promulgation_date": "1965-03-31",
        },
        "revision_info": {
            "law_revision_id": f"{LAW_ID}_{as_of.replace('-', '')}_429AC0000000004",
            "law_title": "所得税法",
            "amendment_promulgate_date": "2017-03-31",
            "amendment_enforcement_date": as_of,
            "amendment_law_num": "平成二十九年法律第四号",
        },
        "law_full_text": {
            "tag": "Law",
            "attr": {"Era": "Showa", "Year": "40"},
            "children": [
                {
                    "tag": "LawBody",
                    "attr": {},
                    "children": [
                        _article("89", "（税率）", "百九十五万円以下の金額は百分の五"),
                        {
                            "tag": "SupplProvision",
                            "attr": {},
                            "children": [
                                _article("89", "（経過措置）", "必要な経過措置は政令で定める")
                            ],
                        },
                    ],
                }
            ],
        },
    }


def test_select_revision_dates_starts_on_april_first_and_deduplicates():
    payload = {
        "law_info": {"law_id": LAW_ID},
        "revisions": [
            {
                "law_revision_id": "before",
                "amendment_enforcement_date": "2017-03-31",
            },
            {"law_revision_id": "a", "amendment_enforcement_date": "2017-04-01"},
            {"law_revision_id": "b", "amendment_enforcement_date": "2017-04-01"},
            {"law_revision_id": "c", "amendment_enforcement_date": "2018-01-01"},
            {"law_revision_id": "future", "amendment_enforcement_date": "2027-01-01"},
        ],
    }
    selected = select_revision_dates(
        payload,
        start=date(2017, 4, 1),
        through=date(2026, 7, 22),
    )
    assert [item.enforcement_date.isoformat() for item in selected] == [
        "2017-04-01",
        "2018-01-01",
    ]
    assert selected[0].revision_ids == ("a", "b")


def test_parse_snapshot_separates_main_and_supplementary_articles():
    records, inventory = parse_egov_snapshot(
        _snapshot("2017-04-01"),
        law=JapanEgovLaw(LAW_ID, title="所得税法"),
        version="jp-rulespec-2017-04-01",
        as_of=date(2017, 4, 1),
        source_path="sources/jp/statute/test.json",
        source_sha256="a" * 64,
    )
    paths = {record.citation_path for record in records}
    base = f"jp/statute/e-gov/{LAW_ID.lower()}/as-of/2017-04-01"
    assert base in paths
    assert f"{base}/article/89" in paths
    assert f"{base}/supplementary/1/article/89" in paths
    assert len(records) == len(inventory) == 3
    main = next(record for record in records if record.citation_path.endswith("/article/89"))
    assert "百九十五万円以下" in main.body
    assert main.language == "ja"
    assert main.metadata["dates"]["law_number_era_year"]["normalized_start"] == (
        "1965-01-01"
    )


def test_extract_retains_json_and_writes_complete_coverage(tmp_path):
    revisions = {
        "law_info": {"law_id": LAW_ID},
        "revisions": [
            {"law_revision_id": "a", "amendment_enforcement_date": "2017-04-01"},
            {"law_revision_id": "b", "amendment_enforcement_date": "2018-01-01"},
        ],
    }
    payloads = {
        f"{EGOV_API_BASE}/law_revisions/{LAW_ID}": json.dumps(
            revisions, ensure_ascii=False
        ).encode(),
        f"{EGOV_API_BASE}/law_data/{LAW_ID}?asof=2017-04-01": json.dumps(
            _snapshot("2017-04-01"), ensure_ascii=False
        ).encode(),
        f"{EGOV_API_BASE}/law_data/{LAW_ID}?asof=2018-01-01": json.dumps(
            _snapshot("2018-01-01"), ensure_ascii=False
        ).encode(),
    }

    report = extract_japan_egov(
        CorpusArtifactStore(tmp_path / "corpus"),
        version="jp-rulespec-2026-07-22",
        laws=(JapanEgovLaw(LAW_ID, title="所得税法"),),
        through=date(2018, 1, 1),
        transport=payloads.__getitem__,
    )

    assert report.law_count == 1
    assert report.snapshot_count == 2
    assert report.provisions_written == 6
    assert report.coverage.complete
    assert len(report.source_paths) == 2
    assert all(path.exists() for path in report.source_paths)
    coverage = json.loads(report.coverage_path.read_text())
    assert coverage["source_count"] == coverage["provision_count"] == 6
