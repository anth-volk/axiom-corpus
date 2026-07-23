#!/usr/bin/env python3
"""Build the deterministic unsigned Japan Wave 1 experimental release manifest."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
from typing import Any

ARTIFACTS = (
    "inventory/jp/statute/2017-04-01-jp-wave1-full.json",
    "provisions/jp/statute/2017-04-01-jp-wave1-full.jsonl",
    "coverage/jp/statute/2017-04-01-jp-wave1-full.json",
    "inventory/jp/regulation/2017-04-01-jp-wave1-regulations.json",
    "provisions/jp/regulation/2017-04-01-jp-wave1-regulations.jsonl",
    "coverage/jp/regulation/2017-04-01-jp-wave1-regulations.json",
    "inventory/jp/guidance/2017-04-01-jp-wave1-agency-guidance.json",
    "provisions/jp/guidance/2017-04-01-jp-wave1-agency-guidance.jsonl",
    "coverage/jp/guidance/2017-04-01-jp-wave1-agency-guidance.json",
)

PROVISION_ARTIFACTS = (
    ("statute", ARTIFACTS[1]),
    ("regulation", ARTIFACTS[4]),
    ("guidance", ARTIFACTS[7]),
)

COVERAGE_ARTIFACTS = (ARTIFACTS[2], ARTIFACTS[5], ARTIFACTS[8])


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _source_snapshot(
    corpus_root: Path, document_class: str, record: dict[str, Any]
) -> dict[str, Any]:
    source_path = str(record["source_path"])
    source_sha256 = record.get("metadata", {}).get("source_sha256")
    if not source_sha256:
        source_sha256 = _sha256(corpus_root / source_path)
    snapshot: dict[str, Any] = {
        "document_class": document_class,
        "source_id": record["source_id"],
        "source_as_of": record["source_as_of"],
        "source_path": source_path,
        "sha256": source_sha256,
    }
    revision_id = record.get("identifiers", {}).get("e-gov:law-revision-id")
    if revision_id:
        snapshot["e_gov_law_revision_id"] = revision_id
    return snapshot


def _source_snapshots(corpus_root: Path) -> list[dict[str, Any]]:
    snapshots_by_path: dict[str, dict[str, Any]] = {}
    for document_class, relative in PROVISION_ARTIFACTS:
        with (corpus_root / relative).open("rb") as stream:
            for line in stream:
                if b'"kind": "document"' not in line:
                    continue
                snapshot = _source_snapshot(
                    corpus_root, document_class, json.loads(line)
                )
                source_path = snapshot["source_path"]
                prior = snapshots_by_path.setdefault(source_path, snapshot)
                if prior["sha256"] != snapshot["sha256"]:
                    raise ValueError(f"source hash drift within {source_path}")
    return sorted(
        snapshots_by_path.values(),
        key=lambda item: (
            item["document_class"],
            item["source_id"],
            item["source_as_of"],
            item["source_path"],
        ),
    )


def build_manifest(corpus_root: Path) -> dict[str, Any]:
    source_snapshots = _source_snapshots(corpus_root)
    artifacts = []
    for relative in ARTIFACTS:
        path = corpus_root / relative
        artifacts.append(
            {
                "path": f"data/corpus/{relative}",
                "bytes": path.stat().st_size,
                "sha256": _sha256(path),
            }
        )
    coverage = [
        json.loads((corpus_root / relative).read_text())
        for relative in COVERAGE_ARTIFACTS
    ]
    return {
        "format": "anth-volk/axiom-corpus-experimental-release/v1",
        "release": "jp-wave1-2017-04-01-v0-5-0",
        "status": "experimental-unsigned",
        "jurisdiction": "jp",
        "document_classes": ["statute", "regulation", "guidance"],
        "inclusive_start": "2017-04-01",
        "snapshot_through": "2026-07-23",
        "source_freeze": "2026-07-23",
        "upstream_api": "https://laws.e-gov.go.jp/api/2",
        "generator_manifests": [
            "manifests/jp-wave1-egov.yaml",
            "manifests/jp-wave1-egov-regulations.yaml",
            "manifests/jp-wave1-agency-guidance.yaml",
        ],
        "source_snapshot_count": len(source_snapshots),
        "source_snapshots": source_snapshots,
        "artifacts": artifacts,
        "coverage": coverage,
        "signature": None,
        "canonical_axiom_release": False,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--corpus-root",
        type=Path,
        default=Path("data/corpus"),
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=Path(
            "manifests/experimental-releases/"
            "jp-wave1-2017-04-01-v0.5.0.json"
        ),
    )
    args = parser.parse_args()
    payload = build_manifest(args.corpus_root.resolve())
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    print(
        json.dumps(
            {
                "output": str(args.output),
                "source_snapshots": payload["source_snapshot_count"],
                "artifacts": len(payload["artifacts"]),
            }
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
