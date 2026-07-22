from __future__ import annotations

import json
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
RELEASE = ROOT / "manifests/experimental-releases/jp-wave1-2017-04-01-v0.2.0.json"
LATEST_RELEASE = ROOT / "manifests/experimental-releases/jp-wave1-2017-04-01-v0.3.0.json"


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
    payload = json.loads(LATEST_RELEASE.read_text())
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


def test_japan_agency_manifest_preserves_japanese_calendar_metadata():
    payload = yaml.safe_load((ROOT / "manifests/jp-wave1-agency-guidance.yaml").read_text())
    documents = {item["source_id"]: item for item in payload["documents"]}
    pension = documents["jp-jps-national-pension-contribution-history"]
    employment = documents["jp-mhlw-employment-insurance-rates-fy2017"]
    assert pension["language"] == employment["language"] == "ja"
    assert pension["expression_date"] == employment["expression_date"] == "2017-04-01"
    assert employment["metadata"]["original_date"] == "平成29年度"
    assert employment["metadata"]["normalized_period"] == "2017-04-01/2018-03-31"
    assert employment["extraction"] == {"segmentation": "single_block"}
