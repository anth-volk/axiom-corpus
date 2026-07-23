from __future__ import annotations

import json
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
RELEASE = ROOT / "manifests/experimental-releases/jp-wave1-2017-04-01-v0.2.0.json"
APPENDIX_RELEASE = (
    ROOT / "manifests/experimental-releases/jp-wave1-2017-04-01-v0.3.0.json"
)
PENSION_RELEASE = (
    ROOT / "manifests/experimental-releases/jp-wave1-2017-04-01-v0.4.0.json"
)
LATEST_RELEASE = (
    ROOT / "manifests/experimental-releases/jp-wave1-2017-04-01-v0.5.0.json"
)


def test_japan_experimental_release_is_explicitly_unsigned_and_complete():
    payload = json.loads(RELEASE.read_text())
    assert payload["release"] == "jp-wave1-2017-04-01-v0-2-0"
    assert payload["inclusive_start"] == "2017-04-01"
    assert payload["status"] == "experimental-unsigned"
    assert payload["signature"] is None
    assert payload["canonical_axiom_release"] is False
    assert len(payload["source_snapshots"]) == 11
    assert all(item["complete"] for item in payload["coverage"])


def test_japan_appendix_table_release_is_explicitly_unsigned_and_complete():
    payload = json.loads(APPENDIX_RELEASE.read_text())
    assert payload["release"] == "jp-wave1-2017-04-01-v0-3-0"
    assert payload["inclusive_start"] == "2017-04-01"
    assert payload["status"] == "experimental-unsigned"
    assert payload["signature"] is None
    assert payload["canonical_axiom_release"] is False
    statute = next(
        item for item in payload["coverage"] if item["document_class"] == "statute"
    )
    assert statute["source_count"] == statute["provision_count"] == 6822
    assert statute["matched_count"] == 6822


def test_japan_public_pension_guidance_release_is_unsigned_and_complete():
    payload = json.loads(PENSION_RELEASE.read_text())
    assert payload["release"] == "jp-wave1-2017-04-01-v0-4-0"
    assert payload["inclusive_start"] == "2017-04-01"
    assert payload["status"] == "experimental-unsigned"
    assert payload["signature"] is None
    assert payload["canonical_axiom_release"] is False
    assert len(payload["source_snapshots"]) == 13
    statute = next(
        item for item in payload["coverage"] if item["document_class"] == "statute"
    )
    assert statute["source_count"] == statute["provision_count"] == 7159
    assert statute["matched_count"] == 7159
    guidance = next(
        item for item in payload["coverage"] if item["document_class"] == "guidance"
    )
    assert guidance["source_count"] == guidance["provision_count"] == 7
    assert guidance["matched_count"] == 7


def test_japan_wave1_full_source_release_is_unsigned_and_complete():
    payload = json.loads(LATEST_RELEASE.read_text())
    assert payload["release"] == "jp-wave1-2017-04-01-v0-5-0"
    assert payload["inclusive_start"] == "2017-04-01"
    assert payload["snapshot_through"] == "2026-07-23"
    assert payload["status"] == "experimental-unsigned"
    assert payload["signature"] is None
    assert payload["canonical_axiom_release"] is False
    assert payload["document_classes"] == ["statute", "regulation", "guidance"]
    assert payload["source_snapshot_count"] == len(payload["source_snapshots"]) == 725
    assert len(payload["artifacts"]) == 9
    coverage = {item["document_class"]: item for item in payload["coverage"]}
    assert set(coverage) == {"statute", "regulation", "guidance"}
    assert all(item["complete"] for item in coverage.values())
    assert coverage["statute"]["provision_count"] == 481379
    assert coverage["regulation"]["provision_count"] == 340095
    assert coverage["guidance"]["provision_count"] == 131


def test_japan_agency_manifest_preserves_japanese_calendar_metadata():
    payload = yaml.safe_load((ROOT / "manifests/jp-wave1-agency-guidance.yaml").read_text())
    documents = {item["source_id"]: item for item in payload["documents"]}
    pension = documents["jp-jps-national-pension-contribution-history"]
    employment = documents["jp-mhlw-employment-insurance-rates-fy2017"]
    income_tax = documents["jp-nta-public-pension-tax-no-1600"]
    assert pension["language"] == employment["language"] == "ja"
    assert income_tax["language"] == "ja"
    assert pension["expression_date"] == employment["expression_date"] == "2017-04-01"
    assert income_tax["expression_date"] == "2025-04-01"
    assert employment["metadata"]["original_date"] == "平成29年度"
    assert employment["metadata"]["normalized_period"] == "2017-04-01/2018-03-31"
    assert employment["extraction"] == {"segmentation": "single_block"}
    assert income_tax["metadata"]["original_historical_period"] == (
        "平成17年分から令和元年分まで"
    )
    assert income_tax["metadata"]["original_as_of"] == "令和7年4月1日"
    assert income_tax["metadata"]["validation_tax_year"] == 2017
    assert income_tax["extraction"]["segmentation"] == "anchor_range"
    assert income_tax["extraction"]["html_drop_selectors"] == [".contents-feedback"]
    assert income_tax["extraction"]["citation_suffix"] == (
        "historical-public-pension-calculation"
    )
