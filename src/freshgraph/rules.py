"""Structural bundle validation rules — pure, zero persistence.

Ported from Knowledge Atlas (`app/rules.py`) with `require_type` defaulting to `False`
so general Markdown KBs validate cleanly alongside strict OKF bundles.
"""

from __future__ import annotations

from collections.abc import Iterable

from freshgraph.links import resolved_links
from freshgraph.models import BundleEntry, BundleValidation, Document, ValidationIssue
from freshgraph.parser import (
    InvalidFrontmatterError,
    MissingTypeError,
    derive_id,
    is_structural_file,
    parse_document,
)

EntryInput = tuple[str, str] | BundleEntry


def _unpack_entry(entry: EntryInput) -> tuple[str, str]:
    if isinstance(entry, BundleEntry):
        return entry.rel_path, entry.text
    return entry


def validate_bundle(
    entries: Iterable[EntryInput],
    *,
    require_type: bool = False,
) -> BundleValidation:
    """Validate structural health (frontmatter, optional `type`, duplicate IDs, dangling links)."""
    issues: list[ValidationIssue] = []
    parsed: list[tuple[str, Document]] = []
    id_paths: dict[str, list[str]] = {}

    for entry in entries:
        rel_path, text = _unpack_entry(entry)
        if is_structural_file(rel_path):
            continue
        doc_id = derive_id(rel_path)
        id_paths.setdefault(doc_id, []).append(rel_path)
        try:
            doc = parse_document(rel_path, text, bundle="", require_type=require_type)
        except MissingTypeError as exc:
            issues.append(ValidationIssue(rel_path, doc_id, "missing_type", "error", str(exc)))
            continue
        except InvalidFrontmatterError as exc:
            issues.append(
                ValidationIssue(rel_path, doc_id, "invalid_frontmatter", "error", str(exc))
            )
            continue
        parsed.append((rel_path, doc))

    for doc_id, paths in id_paths.items():
        if len(paths) > 1:
            for path in paths:
                issues.append(
                    ValidationIssue(
                        path,
                        doc_id,
                        "duplicate_id",
                        "error",
                        f"document id {doc_id!r} produced by {len(paths)} files",
                    )
                )

    known = {doc.id for _, doc in parsed}
    for rel_path, doc in parsed:
        for target, _anchor in resolved_links(doc.id, doc.body):
            if target not in known:
                issues.append(
                    ValidationIssue(
                        rel_path,
                        doc.id,
                        "dangling_link",
                        "warning",
                        f"link target {target!r} not found in bundle",
                    )
                )

    return BundleValidation(issues=issues, doc_count=len(parsed))
