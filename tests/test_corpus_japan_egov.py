from __future__ import annotations

import json
from datetime import date
from types import SimpleNamespace

import pytest
import yaml

import axiom_corpus.corpus.japan_egov as japan_egov
from axiom_corpus.corpus.artifacts import CorpusArtifactStore
from axiom_corpus.corpus.japan_egov import (
    EGOV_API_BASE,
    JapanEgovLaw,
    _appendix_table_slug,
    _article_slug,
    _first_tag_text,
    _leaf_text,
    _mapping,
    _render_appendix_table,
    _request_bytes,
    extract_japan_egov,
    load_japan_egov_laws,
    main,
    parse_egov_snapshot,
    select_revision_dates,
)
from axiom_corpus.corpus.models import DocumentClass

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
                "children": [{"tag": "ParagraphSentence", "attr": {}, "children": [sentence]}],
            },
        ],
    }


def _appendix_table(title: str = "別表第五") -> dict:
    return {
        "tag": "AppdxTable",
        "attr": {},
        "children": [
            {"tag": "AppdxTableTitle", "attr": {}, "children": [title]},
            {
                "tag": "RelatedArticleNum",
                "attr": {},
                "children": ["（第二十八条関係）"],
            },
            {
                "tag": "TableStruct",
                "attr": {},
                "children": [
                    {"tag": "TableStructTitle", "attr": {}, "children": ["（一）"]},
                    {
                        "tag": "Table",
                        "attr": {},
                        "children": [
                            {
                                "tag": "TableRow",
                                "attr": {},
                                "children": [
                                    {
                                        "tag": "TableColumn",
                                        "attr": {},
                                        "children": ["６５１，０００円未満"],
                                    },
                                    {
                                        "tag": "TableColumn",
                                        "attr": {},
                                        "children": ["０"],
                                    },
                                ],
                            }
                        ],
                    },
                ],
            },
            {
                "tag": "Remarks",
                "attr": {},
                "children": ["（備考）一円未満の端数は切り捨てる。"],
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
                        _appendix_table(),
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


def test_select_revision_dates_does_not_predate_a_new_law():
    payload = {
        "law_info": {
            "law_id": "502CO0000000246",
            "promulgation_date": "2020-08-14",
        },
        "revisions": [
            {
                "law_revision_id": "502CO0000000246_20200901_000000000000000",
                "amendment_enforcement_date": "2020-09-01",
            }
        ],
    }
    selected = select_revision_dates(
        payload,
        start=date(2017, 4, 1),
        through=date(2026, 7, 23),
    )
    assert [item.enforcement_date.isoformat() for item in selected] == ["2020-09-01"]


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
    assert f"{base}/appendix-table/5" in paths
    assert len(records) == len(inventory) == 4
    main = next(record for record in records if record.citation_path.endswith("/article/89"))
    assert "百九十五万円以下" in main.body
    assert main.language == "ja"
    assert main.metadata["dates"]["law_number_era_year"]["normalized_start"] == ("1965-01-01")
    appendix = next(record for record in records if record.kind == "appendix-table")
    assert appendix.body.splitlines() == [
        "別表第五",
        "（第二十八条関係）",
        "（一）",
        "６５１，０００円未満 | ０",
        "（備考）一円未満の端数は切り捨てる。",
    ]
    assert appendix.metadata["appendix_table_index"] == 1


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
    assert report.provisions_written == 8
    assert report.coverage.complete
    assert len(report.source_paths) == 2
    assert all(path.exists() for path in report.source_paths)
    coverage = json.loads(report.coverage_path.read_text())
    assert coverage["source_count"] == coverage["provision_count"] == 8


def test_manifest_loader_accepts_defaults_and_rejects_bad_shapes(tmp_path):
    manifest = tmp_path / "jp.yaml"
    manifest.write_text(
        yaml.safe_dump({"documents": [{"law_id": LAW_ID, "title": "所得税法"}]}),
        encoding="utf-8",
    )
    assert load_japan_egov_laws(manifest) == (JapanEgovLaw(LAW_ID, title="所得税法"),)

    for payload, message in [
        ({}, "documents list"),
        ({"documents": ["bad"]}, "must be a mapping"),
        ({"documents": []}, "select at least one law"),
        ({"documents": [{"law_id": LAW_ID}, {"law_id": LAW_ID}]}, "duplicate"),
    ]:
        manifest.write_text(yaml.safe_dump(payload), encoding="utf-8")
        with pytest.raises(ValueError, match=message):
            load_japan_egov_laws(manifest)


def test_adapter_accepts_one_japanese_regulation_scope(tmp_path):
    revisions = {
        "law_info": {"law_id": LAW_ID},
        "revisions": [],
    }
    payloads = {
        f"{EGOV_API_BASE}/law_revisions/{LAW_ID}": json.dumps(revisions).encode(),
        f"{EGOV_API_BASE}/law_data/{LAW_ID}?asof=2017-04-01": json.dumps(
            _snapshot("2017-04-01"), ensure_ascii=False
        ).encode(),
    }
    report = extract_japan_egov(
        CorpusArtifactStore(tmp_path / "corpus"),
        version="jp-regulations",
        laws=(
            JapanEgovLaw(
                LAW_ID,
                title="所得税法施行令",
                document_class=DocumentClass.REGULATION.value,
            ),
        ),
        through=date(2017, 4, 1),
        transport=payloads.__getitem__,
    )
    assert report.inventory_path.parts[-3:-1] == ("jp", "regulation")
    assert report.coverage.document_class == DocumentClass.REGULATION.value


def test_adapter_rejects_mixed_and_unknown_document_classes(tmp_path):
    with pytest.raises(ValueError, match="one jp document class"):
        extract_japan_egov(
            CorpusArtifactStore(tmp_path / "mixed"),
            version="mixed",
            laws=(
                JapanEgovLaw(LAW_ID),
                JapanEgovLaw(
                    "340CO0000000096",
                    document_class=DocumentClass.REGULATION.value,
                ),
            ),
            through=date(2017, 4, 1),
        )
    with pytest.raises(ValueError, match="unsupported Japan e-Gov document class"):
        extract_japan_egov(
            CorpusArtifactStore(tmp_path / "unknown"),
            version="unknown",
            laws=(JapanEgovLaw(LAW_ID, document_class="unknown"),),
            through=date(2017, 4, 1),
        )


@pytest.mark.parametrize(
    "payload,message",
    [
        ({}, "law_info"),
        ({"law_info": {}, "revisions": []}, "law_id"),
        ({"law_info": {"law_id": LAW_ID}}, "revisions"),
    ],
)
def test_revision_selector_rejects_missing_contract_fields(payload, message):
    with pytest.raises(ValueError, match=message):
        select_revision_dates(payload, start=date(2017, 4, 1), through=date(2017, 4, 1))


def test_revision_selector_ignores_malformed_rows():
    payload = {
        "law_info": {"law_id": LAW_ID},
        "revisions": [None, {}, {"amendment_enforcement_date": "not-a-date"}],
    }
    selected = select_revision_dates(payload, start=date(2017, 4, 1), through=date(2017, 4, 1))
    assert selected[0].revision_ids == ()


def test_snapshot_rejects_wrong_law_id_and_missing_article_number():
    wrong = _snapshot("2017-04-01")
    wrong["law_info"]["law_id"] = "wrong"
    with pytest.raises(ValueError, match="does not match"):
        parse_egov_snapshot(
            wrong,
            law=JapanEgovLaw(LAW_ID),
            version="test",
            as_of=date(2017, 4, 1),
            source_path="source.json",
            source_sha256="a" * 64,
        )

    missing = _snapshot("2017-04-01")
    article = missing["law_full_text"]["children"][0]["children"][0]
    article["attr"] = {}
    with pytest.raises(ValueError, match="attr.Num"):
        parse_egov_snapshot(
            missing,
            law=JapanEgovLaw(LAW_ID),
            version="test",
            as_of=date(2017, 4, 1),
            source_path="source.json",
            source_sha256="a" * 64,
        )


def test_duplicate_main_article_numbers_get_stable_suffixes():
    snapshot = _snapshot("2017-04-01")
    law_body = snapshot["law_full_text"]["children"][0]
    law_body["children"].insert(1, _article("89", "（再掲）", "再掲本文"))
    records, _ = parse_egov_snapshot(
        snapshot,
        law=JapanEgovLaw(LAW_ID),
        version="test",
        as_of=date(2017, 4, 1),
        source_path="source.json",
        source_sha256="a" * 64,
    )
    assert any(record.citation_path.endswith("/article/89-2") for record in records)


def test_appendix_table_slugs_and_duplicate_titles_are_stable():
    snapshot = _snapshot("2017-04-01")
    law_body = snapshot["law_full_text"]["children"][0]
    law_body["children"].extend([_appendix_table(), _appendix_table("別表（附則関係）")])
    records, _ = parse_egov_snapshot(
        snapshot,
        law=JapanEgovLaw(LAW_ID),
        version="test",
        as_of=date(2017, 4, 1),
        source_path="source.json",
        source_sha256="a" * 64,
    )
    paths = {record.citation_path for record in records}
    assert any(path.endswith("/appendix-table/5-2") for path in paths)
    assert any(path.endswith("/appendix-table/unnumbered-3") for path in paths)
    assert _appendix_table_slug("別表第１２", index=99) == "12"
    assert _appendix_table_slug("別表（第四十三条関係）", index=2) == "unnumbered-2"


def test_appendix_table_renderer_skips_empty_cells_and_optional_labels():
    table = {
        "tag": "AppdxTable",
        "children": [
            {
                "tag": "TableStruct",
                "children": [
                    {
                        "tag": "TableRow",
                        "children": [
                            {"tag": "TableColumn", "children": []},
                            {"tag": "TableColumn", "children": ["金額"]},
                        ],
                    }
                ],
            }
        ],
    }
    assert _render_appendix_table(table) == " | 金額"


def test_adapter_fail_closed_helpers_and_http_transport(monkeypatch):
    with pytest.raises(ValueError, match="at least one"):
        extract_japan_egov(
            CorpusArtifactStore("/tmp/unused-jp-corpus"),
            version="test",
            laws=(),
            through=date(2017, 4, 1),
        )
    with pytest.raises(ValueError, match="must not precede"):
        extract_japan_egov(
            CorpusArtifactStore("/tmp/unused-jp-corpus"),
            version="test",
            laws=(JapanEgovLaw(LAW_ID),),
            through=date(2017, 3, 31),
        )
    with pytest.raises(ValueError, match="missing test"):
        _mapping(None, "test")
    with pytest.raises(ValueError, match="unsafe"):
        _article_slug("条")
    assert _first_tag_text({"tag": "Law", "children": []}, "Article") is None
    assert _leaf_text(["a", {"children": ["b"]}, 3]) == "ab"

    response = SimpleNamespace(content=b"official", raise_for_status=lambda: None)
    monkeypatch.setattr(japan_egov.requests, "get", lambda *args, **kwargs: response)
    assert _request_bytes("https://example.test") == b"official"


def test_http_transport_retries_transient_failures(monkeypatch):
    response = SimpleNamespace(content=b"official", raise_for_status=lambda: None)
    outcomes = iter(
        [
            japan_egov.requests.ConnectionError("temporary DNS failure"),
            response,
        ]
    )

    def get(*args, **kwargs):
        outcome = next(outcomes)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    delays = []
    monkeypatch.setattr(japan_egov.requests, "get", get)
    monkeypatch.setattr(japan_egov.time, "sleep", delays.append)
    assert _request_bytes("https://example.test") == b"official"
    assert delays == [1]


def test_main_prints_machine_readable_summary(monkeypatch, capsys, tmp_path):
    report = SimpleNamespace(
        version="jp-test",
        law_count=1,
        snapshot_count=1,
        provisions_written=2,
        coverage=SimpleNamespace(complete=True),
    )
    monkeypatch.setattr(japan_egov, "load_japan_egov_laws", lambda path: (JapanEgovLaw(LAW_ID),))
    monkeypatch.setattr(japan_egov, "extract_japan_egov", lambda *args, **kwargs: report)
    assert (
        main(
            [
                "--manifest",
                str(tmp_path / "manifest.yaml"),
                "--base",
                str(tmp_path),
                "--version",
                "jp-test",
                "--through",
                "2017-04-01",
            ]
        )
        == 0
    )
    assert json.loads(capsys.readouterr().out)["coverage_complete"] is True
