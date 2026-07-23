"""Japanese e-Gov Law API v2 source-first corpus adapter.

The adapter retains every JSON response byte-for-byte and emits normalized
provisions for articles and statutory appendix tables. Snapshot identity
includes the e-Gov law ID and the Gregorian as-of date; original Japanese era
expressions remain in metadata.
"""

from __future__ import annotations

import argparse
import json
import re
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any

import requests
import yaml

from axiom_corpus.corpus.artifacts import CorpusArtifactStore, sha256_bytes
from axiom_corpus.corpus.coverage import ProvisionCoverageReport
from axiom_corpus.corpus.japanese_dates import (
    japanese_number,
    normalize_era_year_in_law_number,
)
from axiom_corpus.corpus.models import DocumentClass, ProvisionRecord, SourceInventoryItem
from axiom_corpus.corpus.supabase import deterministic_provision_id

EGOV_API_BASE = "https://laws.e-gov.go.jp/api/2"
EGOV_SOURCE_AUTHORITY = "Digital Agency, Government of Japan (e-Gov Law Search)"
EGOV_SOURCE_FORMAT = "e-gov-law-api-v2-json"
EGOV_HEADERS = {
    "Accept": "application/json",
    "User-Agent": "anth-volk-japan-rules/0.1 (+https://github.com/anth-volk/rulespec-jp)",
}


@dataclass(frozen=True)
class JapanEgovLaw:
    """One e-Gov law selected for ingestion."""

    law_id: str
    title: str | None = None
    document_class: str = DocumentClass.STATUTE.value
    jurisdiction: str = "jp"

    @property
    def citation_law_id(self) -> str:
        return self.law_id.lower()


@dataclass(frozen=True)
class JapanEgovRevision:
    """One distinct effective-date snapshot selected from e-Gov history."""

    law_id: str
    enforcement_date: date
    revision_ids: tuple[str, ...]


@dataclass(frozen=True)
class JapanEgovExtractReport:
    """Artifact paths and coverage for one Japanese ingest run."""

    version: str
    law_count: int
    snapshot_count: int
    provisions_written: int
    inventory_path: Path
    provisions_path: Path
    coverage_path: Path
    coverage: ProvisionCoverageReport
    source_paths: tuple[Path, ...]


def load_japan_egov_laws(path: str | Path) -> tuple[JapanEgovLaw, ...]:
    """Load a ``documents`` manifest for Japanese e-Gov laws."""

    payload = yaml.safe_load(Path(path).read_text())
    if not isinstance(payload, dict) or not isinstance(payload.get("documents"), list):
        raise ValueError("Japan e-Gov manifest must contain a documents list")
    laws: list[JapanEgovLaw] = []
    seen: set[str] = set()
    for item in payload["documents"]:
        if not isinstance(item, dict):
            raise ValueError("each Japan e-Gov manifest document must be a mapping")
        law_id = str(item["law_id"]).strip()
        if not law_id or law_id in seen:
            raise ValueError(f"empty or duplicate e-Gov law_id: {law_id!r}")
        seen.add(law_id)
        laws.append(
            JapanEgovLaw(
                law_id=law_id,
                title=item.get("title"),
                document_class=str(item.get("document_class", DocumentClass.STATUTE.value)),
                jurisdiction=str(item.get("jurisdiction", "jp")),
            )
        )
    if not laws:
        raise ValueError("Japan e-Gov manifest must select at least one law")
    return tuple(laws)


def select_revision_dates(
    payload: Mapping[str, Any],
    *,
    start: date,
    through: date,
) -> tuple[JapanEgovRevision, ...]:
    """Select one consolidated snapshot per distinct effective date."""

    law_info = payload.get("law_info")
    if not isinstance(law_info, Mapping):
        raise ValueError("e-Gov revision response is missing law_info")
    law_id = str(law_info.get("law_id", "")).strip()
    if not law_id:
        raise ValueError("e-Gov revision response is missing law_id")
    raw_revisions = payload.get("revisions")
    if not isinstance(raw_revisions, list):
        raise ValueError("e-Gov revision response is missing revisions")

    dated_revisions: list[tuple[date, str]] = []
    for row in raw_revisions:
        if not isinstance(row, Mapping):
            continue
        raw_date = row.get("amendment_enforcement_date")
        if not isinstance(raw_date, str):
            continue
        try:
            enforcement_date = date.fromisoformat(raw_date)
        except ValueError:
            continue
        revision_id = str(row.get("law_revision_id", "")).strip()
        dated_revisions.append((enforcement_date, revision_id))

    # A consolidated ``start`` snapshot is valid only when the law was already
    # in force then.  This matters for Wave 1 regulations first enacted after
    # 2017: e-Gov correctly returns 404 for an as-of date before their first
    # enforcement.  Older fixtures and exceptional responses without a usable
    # revision history fall back to the promulgation date, then to the historic
    # baseline behavior.
    first_enforcement = min(
        (enforcement_date for enforcement_date, _ in dated_revisions),
        default=None,
    )
    raw_promulgation = law_info.get("promulgation_date")
    try:
        promulgation = (
            date.fromisoformat(raw_promulgation) if isinstance(raw_promulgation, str) else None
        )
    except ValueError:
        promulgation = None
    existed_at_start = (
        first_enforcement <= start
        if first_enforcement is not None
        else promulgation is None or promulgation <= start
    )

    by_date: dict[date, list[str]] = {start: []} if existed_at_start else {}
    for enforcement_date, revision_id in dated_revisions:
        if start <= enforcement_date <= through and revision_id:
            by_date.setdefault(enforcement_date, []).append(revision_id)

    return tuple(
        JapanEgovRevision(
            law_id=law_id,
            enforcement_date=enforcement_date,
            revision_ids=tuple(sorted(revision_ids)),
        )
        for enforcement_date, revision_ids in sorted(by_date.items())
    )


def parse_egov_snapshot(
    payload: Mapping[str, Any],
    *,
    law: JapanEgovLaw,
    version: str,
    as_of: date,
    source_path: str,
    source_sha256: str,
) -> tuple[tuple[ProvisionRecord, ...], tuple[SourceInventoryItem, ...]]:
    """Convert one retained e-Gov snapshot into articles and appendix tables."""

    law_info = _mapping(payload.get("law_info"), "law_info")
    revision_info = _mapping(payload.get("revision_info"), "revision_info")
    law_tree = _mapping(payload.get("law_full_text"), "law_full_text")
    response_law_id = str(law_info.get("law_id", ""))
    if response_law_id != law.law_id:
        raise ValueError(f"e-Gov response law_id {response_law_id!r} does not match {law.law_id!r}")

    base = (
        f"{law.jurisdiction}/{law.document_class}/e-gov/"
        f"{law.citation_law_id}/as-of/{as_of.isoformat()}"
    )
    source_url = f"{EGOV_API_BASE}/law_data/{law.law_id}?asof={as_of.isoformat()}"
    law_number = str(law_info.get("law_num", ""))
    amendment_number = str(revision_info.get("amendment_law_num", ""))
    date_metadata = {
        "promulgation_date": law_info.get("promulgation_date"),
        "amendment_promulgate_date": revision_info.get("amendment_promulgate_date"),
        "amendment_enforcement_date": revision_info.get("amendment_enforcement_date"),
        "law_number_era_year": _era_year_mapping(law_number),
        "amendment_law_number_era_year": _era_year_mapping(amendment_number),
    }
    title = str(revision_info.get("law_title") or law.title or law_number)
    common_identifiers = {
        "e-gov:law-id": law.law_id,
        "e-gov:law-revision-id": str(revision_info.get("law_revision_id", "")),
    }
    document = ProvisionRecord(
        id=deterministic_provision_id(base),
        jurisdiction=law.jurisdiction,
        document_class=law.document_class,
        citation_path=base,
        heading=title,
        citation_label=law_number,
        body=title,
        version=version,
        source_url=source_url,
        source_path=source_path,
        source_id=law.law_id,
        source_format=EGOV_SOURCE_FORMAT,
        source_document_id=law.law_id,
        source_as_of=as_of.isoformat(),
        expression_date=as_of.isoformat(),
        level=0,
        ordinal=0,
        kind="document",
        language="ja",
        legal_identifier=law_number,
        identifiers=common_identifiers,
        metadata={
            "authority": EGOV_SOURCE_AUTHORITY,
            "source_sha256": source_sha256,
            "dates": date_metadata,
        },
    )
    records = [document]

    article_groups: list[tuple[str, list[Mapping[str, Any]]]] = [
        ("article", list(_articles_outside_supplements(law_tree)))
    ]
    for index, supplement in enumerate(_nodes_with_tag(law_tree, "SupplProvision"), start=1):
        article_groups.append(
            (f"supplementary/{index}/article", list(_nodes_with_tag(supplement, "Article")))
        )

    ordinal = 1
    seen_paths: dict[str, int] = {}
    for prefix, articles in article_groups:
        for article in articles:
            number = str(_mapping(article.get("attr"), "Article.attr").get("Num", "")).strip()
            if not number:
                raise ValueError("e-Gov Article is missing attr.Num")
            slug = _article_slug(number)
            path = f"{base}/{prefix}/{slug}"
            seen_paths[path] = seen_paths.get(path, 0) + 1
            if seen_paths[path] > 1:
                path = f"{path}-{seen_paths[path]}"
            heading = _first_tag_text(article, "ArticleCaption") or _first_tag_text(
                article, "ArticleTitle"
            )
            body = _render_article(article)
            records.append(
                ProvisionRecord(
                    id=deterministic_provision_id(path),
                    jurisdiction=law.jurisdiction,
                    document_class=law.document_class,
                    citation_path=path,
                    heading=heading,
                    citation_label=_first_tag_text(article, "ArticleTitle") or number,
                    body=body,
                    version=version,
                    source_url=source_url,
                    source_path=source_path,
                    source_id=law.law_id,
                    source_format=EGOV_SOURCE_FORMAT,
                    source_document_id=law.law_id,
                    source_as_of=as_of.isoformat(),
                    expression_date=as_of.isoformat(),
                    parent_citation_path=base,
                    parent_id=document.id,
                    level=1,
                    ordinal=ordinal,
                    kind="article",
                    language="ja",
                    legal_identifier=f"{law_number} 第{number}条",
                    identifiers=common_identifiers,
                    metadata={
                        "authority": EGOV_SOURCE_AUTHORITY,
                        "source_sha256": source_sha256,
                        "article_num": number,
                        "dates": date_metadata,
                    },
                )
            )
            ordinal += 1

    for index, appendix_table in enumerate(_nodes_with_tag(law_tree, "AppdxTable"), start=1):
        appendix_title = _first_tag_text(appendix_table, "AppdxTableTitle")
        if not appendix_title:
            raise ValueError("e-Gov AppdxTable is missing AppdxTableTitle")
        slug = _appendix_table_slug(appendix_title, index=index)
        path = f"{base}/appendix-table/{slug}"
        seen_paths[path] = seen_paths.get(path, 0) + 1
        if seen_paths[path] > 1:
            path = f"{path}-{seen_paths[path]}"
        records.append(
            ProvisionRecord(
                id=deterministic_provision_id(path),
                jurisdiction=law.jurisdiction,
                document_class=law.document_class,
                citation_path=path,
                heading=appendix_title,
                citation_label=appendix_title,
                body=_render_appendix_table(appendix_table),
                version=version,
                source_url=source_url,
                source_path=source_path,
                source_id=law.law_id,
                source_format=EGOV_SOURCE_FORMAT,
                source_document_id=law.law_id,
                source_as_of=as_of.isoformat(),
                expression_date=as_of.isoformat(),
                parent_citation_path=base,
                parent_id=document.id,
                level=1,
                ordinal=ordinal,
                kind="appendix-table",
                language="ja",
                legal_identifier=f"{law_number} {appendix_title}",
                identifiers=common_identifiers,
                metadata={
                    "authority": EGOV_SOURCE_AUTHORITY,
                    "source_sha256": source_sha256,
                    "appendix_table_title": appendix_title,
                    "appendix_table_index": index,
                    "dates": date_metadata,
                },
            )
        )
        ordinal += 1

    inventory = tuple(
        SourceInventoryItem(
            citation_path=record.citation_path,
            source_url=source_url,
            source_path=source_path,
            source_format=EGOV_SOURCE_FORMAT,
            sha256=source_sha256,
            metadata={"law_id": law.law_id, "as_of": as_of.isoformat()},
        )
        for record in records
    )
    return tuple(records), inventory


def extract_japan_egov(
    store: CorpusArtifactStore,
    *,
    version: str,
    laws: Sequence[JapanEgovLaw],
    start: date = date(2017, 4, 1),
    through: date,
    transport: Callable[[str], bytes] | None = None,
) -> JapanEgovExtractReport:
    """Fetch, retain, normalize, and cover Japanese e-Gov law snapshots."""

    if not laws:
        raise ValueError("at least one Japanese e-Gov law is required")
    if through < start:
        raise ValueError("through date must not precede the April 1, 2017 start")
    document_classes = {law.document_class for law in laws}
    jurisdictions = {law.jurisdiction for law in laws}
    if len(document_classes) != 1 or jurisdictions != {"jp"}:
        raise ValueError("a Japan e-Gov run must contain one jp document class")
    document_class = next(iter(document_classes))
    try:
        normalized_document_class = DocumentClass(document_class)
    except ValueError as exc:
        raise ValueError(f"unsupported Japan e-Gov document class: {document_class!r}") from exc
    fetch = transport or _request_bytes
    source_paths: list[Path] = []
    snapshot_count = 0
    inventory_path = store.inventory_path("jp", normalized_document_class, version)
    provisions_path = store.provisions_path("jp", normalized_document_class, version)
    coverage_path = store.coverage_path("jp", normalized_document_class, version)
    inventory_path.parent.mkdir(parents=True, exist_ok=True)
    provisions_path.parent.mkdir(parents=True, exist_ok=True)
    citation_paths: set[str] = set()
    duplicate_citations: set[str] = set()
    provision_count = 0
    inventory_tmp: Path | None = None
    provisions_tmp: Path | None = None
    try:
        with (
            NamedTemporaryFile(
                dir=inventory_path.parent,
                mode="w",
                encoding="utf-8",
                delete=False,
            ) as inventory_file,
            NamedTemporaryFile(
                dir=provisions_path.parent,
                mode="w",
                encoding="utf-8",
                delete=False,
            ) as provisions_file,
        ):
            inventory_tmp = Path(inventory_file.name)
            provisions_tmp = Path(provisions_file.name)
            inventory_file.write('{"items":[')
            first_inventory_item = True

            for law in laws:
                revisions_url = f"{EGOV_API_BASE}/law_revisions/{law.law_id}"
                revisions_payload = json.loads(fetch(revisions_url))
                revisions = select_revision_dates(
                    revisions_payload,
                    start=start,
                    through=through,
                )
                for revision in revisions:
                    as_of = revision.enforcement_date
                    source_file = store.source_path(
                        law.jurisdiction,
                        law.document_class,
                        version,
                        f"{law.citation_law_id}/{as_of.isoformat()}.json",
                    )
                    if source_file.is_file():
                        source_bytes = source_file.read_bytes()
                    else:
                        source_url = (
                            f"{EGOV_API_BASE}/law_data/{law.law_id}?asof={as_of.isoformat()}"
                        )
                        source_bytes = fetch(source_url)
                        store.write_bytes(source_file, source_bytes)
                    source_sha = sha256_bytes(source_bytes)
                    source_paths.append(source_file)
                    source_key = str(source_file.relative_to(store.root))
                    snapshot_records, snapshot_inventory = parse_egov_snapshot(
                        json.loads(source_bytes),
                        law=law,
                        version=version,
                        as_of=as_of,
                        source_path=source_key,
                        source_sha256=source_sha,
                    )
                    if len(snapshot_records) != len(snapshot_inventory):
                        raise ValueError("Japan e-Gov snapshot inventory/provision count mismatch")
                    for record, item in zip(
                        snapshot_records,
                        snapshot_inventory,
                        strict=True,
                    ):
                        if record.citation_path != item.citation_path:
                            raise ValueError(
                                "Japan e-Gov snapshot inventory/provision citation mismatch"
                            )
                        if record.citation_path in citation_paths:
                            duplicate_citations.add(record.citation_path)
                        citation_paths.add(record.citation_path)
                        provisions_file.write(
                            json.dumps(record.to_mapping(), sort_keys=True) + "\n"
                        )
                        if not first_inventory_item:
                            inventory_file.write(",")
                        inventory_file.write(json.dumps(item.to_mapping(), sort_keys=True))
                        first_inventory_item = False
                        provision_count += 1
                    snapshot_count += 1
            inventory_file.write("]}\n")
        inventory_tmp.replace(inventory_path)
        provisions_tmp.replace(provisions_path)
    except BaseException:
        for tmp_path in (inventory_tmp, provisions_tmp):
            if tmp_path is not None:
                tmp_path.unlink(missing_ok=True)
        raise

    duplicates = tuple(sorted(duplicate_citations))
    coverage = ProvisionCoverageReport(
        jurisdiction="jp",
        document_class=normalized_document_class.value,
        version=version,
        source_count=provision_count,
        provision_count=provision_count,
        matched_count=len(citation_paths),
        missing_from_provisions=(),
        extra_provisions=(),
        duplicate_source_citations=duplicates,
        duplicate_provision_citations=duplicates,
    )
    store.write_json(coverage_path, coverage.to_mapping())
    if not coverage.complete:
        raise ValueError("Japan e-Gov extraction produced incomplete coverage")
    return JapanEgovExtractReport(
        version=version,
        law_count=len(laws),
        snapshot_count=snapshot_count,
        provisions_written=provision_count,
        inventory_path=inventory_path,
        provisions_path=provisions_path,
        coverage_path=coverage_path,
        coverage=coverage,
        source_paths=tuple(source_paths),
    )


def _request_bytes(url: str) -> bytes:
    """Fetch an e-Gov response, retrying transient transport/server failures."""

    attempts = 5
    for attempt in range(attempts):
        try:
            response = requests.get(url, headers=EGOV_HEADERS, timeout=120)
            response.raise_for_status()
            return response.content
        except requests.RequestException:
            if attempt == attempts - 1:
                raise
            time.sleep(2**attempt)
    raise AssertionError("unreachable")


def _mapping(value: Any, name: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise ValueError(f"e-Gov response is missing {name}")
    return value


def _nodes_with_tag(node: Any, tag: str) -> Iterator[Mapping[str, Any]]:
    if isinstance(node, Mapping):
        if node.get("tag") == tag:
            yield node
        for child in node.get("children", []):
            yield from _nodes_with_tag(child, tag)
    elif isinstance(node, list):
        for child in node:
            yield from _nodes_with_tag(child, tag)


def _articles_outside_supplements(node: Any) -> Iterator[Mapping[str, Any]]:
    if isinstance(node, Mapping):
        if node.get("tag") == "SupplProvision":
            return
        if node.get("tag") == "Article":
            yield node
            return
        for child in node.get("children", []):
            yield from _articles_outside_supplements(child)
    elif isinstance(node, list):
        for child in node:
            yield from _articles_outside_supplements(child)


def _leaf_text(node: Any) -> str:
    if isinstance(node, str):
        return node
    if isinstance(node, Mapping):
        return "".join(_leaf_text(child) for child in node.get("children", []))
    if isinstance(node, list):
        return "".join(_leaf_text(child) for child in node)
    return ""


def _render_article(article: Mapping[str, Any]) -> str:
    lines = [
        text.strip()
        for text in (_leaf_text(child) for child in article.get("children", []))
        if text.strip()
    ]
    return "\n".join(lines)


def _render_appendix_table(appendix_table: Mapping[str, Any]) -> str:
    """Render one e-Gov appendix table without losing row boundaries."""

    lines: list[str] = []
    title = _first_tag_text(appendix_table, "AppdxTableTitle")
    related_articles = _first_tag_text(appendix_table, "RelatedArticleNum")
    if title:
        lines.append(title)
    if related_articles:
        lines.append(related_articles)
    for table_struct in _nodes_with_tag(appendix_table, "TableStruct"):
        structure_title = _first_tag_text(table_struct, "TableStructTitle")
        if structure_title:
            lines.append(structure_title)
        for row in _nodes_with_tag(table_struct, "TableRow"):
            cells = [_leaf_text(column).strip() for column in _nodes_with_tag(row, "TableColumn")]
            if any(cells):
                lines.append(" | ".join(cells))
    for remarks in _nodes_with_tag(appendix_table, "Remarks"):
        text = _leaf_text(remarks).strip()
        if text:
            lines.append(text)
    return "\n".join(lines)


def _first_tag_text(node: Mapping[str, Any], tag: str) -> str | None:
    found = next(_nodes_with_tag(node, tag), None)
    if found is None:
        return None
    text = _leaf_text(found).strip()
    return text or None


def _article_slug(number: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", number.lower().replace("_", "-")).strip("-")
    if not slug:
        raise ValueError(f"unsafe e-Gov article number: {number!r}")
    return slug


def _appendix_table_slug(title: str, *, index: int) -> str:
    """Return a stable ASCII slug for a numbered or unnumbered appendix table."""

    match = re.match(r"^別表第([0-9０-９〇零一二三四五六七八九十百千]+)", title.strip())
    if match:
        return str(japanese_number(match.group(1)))
    return f"unnumbered-{index}"


def _era_year_mapping(law_number: str) -> dict[str, Any] | None:
    normalized = normalize_era_year_in_law_number(law_number)
    return normalized.to_mapping() if normalized else None


def main(argv: Sequence[str] | None = None) -> int:
    """Run the adapter without modifying the shared corpus CLI."""

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", required=True)
    parser.add_argument("--base", default="data/corpus")
    parser.add_argument("--version", required=True)
    parser.add_argument("--start", default="2017-04-01")
    parser.add_argument("--through", required=True)
    args = parser.parse_args(argv)
    report = extract_japan_egov(
        CorpusArtifactStore(args.base),
        version=args.version,
        laws=load_japan_egov_laws(args.manifest),
        start=date.fromisoformat(args.start),
        through=date.fromisoformat(args.through),
    )
    print(
        json.dumps(
            {
                "version": report.version,
                "law_count": report.law_count,
                "snapshot_count": report.snapshot_count,
                "provisions_written": report.provisions_written,
                "coverage_complete": report.coverage.complete,
            },
            indent=2,
            sort_keys=True,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
