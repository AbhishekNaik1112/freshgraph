"""Markdown and OKF frontmatter parsing for FreshGraph.

Ported from Knowledge Atlas (`app/parser.py`) with `type` relaxed to optional
so general Markdown vaults work alongside strict OKF bundles (`require_type=True`).
"""

from __future__ import annotations

import datetime as dt
import re
from typing import Any

import frontmatter
import yaml

from freshgraph.models import Document

KNOWN_FIELDS = {"type", "title", "description", "resource", "tags", "timestamp"}
STRUCTURAL_FILES = {"index.md", "log.md"}

_FENCE_RE = re.compile(r"^\s*(`{3,}|~{3,})")
_H1_RE = re.compile(r"^\s*#\s+(.+?)\s*$")


class MissingTypeError(ValueError):
    """Raised when `require_type=True` and a file lacks a non-empty `type` field."""


class InvalidFrontmatterError(ValueError):
    """Raised when a document has malformed YAML frontmatter."""


def _opt_str(val: object) -> str | None:
    if isinstance(val, str):
        stripped = val.strip()
        return stripped if stripped else None
    return None


def _normalize_path(rel_path: str) -> str:
    p = rel_path.replace("\\", "/").strip()
    if p.startswith("./"):
        p = p[2:]
    return p.lstrip("/")


def is_structural_file(rel_path: str) -> bool:
    """True for index.md / log.md in any directory — grouping/log files, not concepts."""
    basename = _normalize_path(rel_path).rsplit("/", 1)[-1].lower()
    return basename in STRUCTURAL_FILES


def derive_id(rel_path: str) -> str:
    """'tables/users.md' -> 'tables/users'. Normalizes separators, strips leading ./ and /."""
    p = _normalize_path(rel_path)
    if p.lower().endswith(".md"):
        p = p[:-3]
    return p


def normalize_tags(raw: Any) -> list[str]:
    """Normalize string/CSV/list tags into a deduplicated lowercase list preserving order."""
    if raw is None:
        return []
    if isinstance(raw, str):
        parts: list[Any] = raw.split(",")
    elif isinstance(raw, (list, tuple)):
        parts = list(raw)
    else:
        parts = [raw]

    out: list[str] = []
    for part in parts:
        tag = str(part).strip().lower()
        if tag and tag not in out:
            out.append(tag)
    return out


def _coerce_timestamp(raw: Any) -> dt.datetime | None:
    """Coerce YAML date/datetime/ISO string to a timezone-aware UTC datetime."""
    parsed: dt.datetime | None = None
    if isinstance(raw, dt.datetime):
        parsed = raw
    elif isinstance(raw, dt.date):
        parsed = dt.datetime(raw.year, raw.month, raw.day, tzinfo=dt.UTC)
    elif isinstance(raw, str):
        try:
            parsed = dt.datetime.fromisoformat(raw.strip().replace("Z", "+00:00"))
        except ValueError:
            return None
    else:
        return None

    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=dt.UTC)
    return parsed.astimezone(dt.UTC)


def _extract_h1_title(body: str) -> str | None:
    """Return the first Markdown ATX H1 heading outside fenced code blocks."""
    fence_char: str | None = None
    fence_len = 0

    for line in body.splitlines():
        fence_match = _FENCE_RE.match(line)
        if fence_match:
            marker = fence_match.group(1)
            if fence_char is None:
                fence_char = marker[0]
                fence_len = len(marker)
                continue
            if marker[0] == fence_char and len(marker) >= fence_len:
                fence_char = None
                fence_len = 0
                continue
        if fence_char is not None:
            continue

        h1_match = _H1_RE.match(line)
        if h1_match:
            heading = re.sub(r"\s+#+\s*$", "", h1_match.group(1)).strip()
            if heading:
                return heading
    return None


def parse_document(
    rel_path: str,
    raw_text: str,
    bundle: str = "",
    *,
    require_type: bool = False,
) -> Document:
    """Parse a Markdown or OKF file into a `Document`.

    Raises `InvalidFrontmatterError` on malformed YAML, and `MissingTypeError`
    only when `require_type=True` and `type` is absent/blank.
    """
    try:
        post = frontmatter.loads(raw_text)
    except yaml.YAMLError as exc:
        raise InvalidFrontmatterError(f"{rel_path!r} has invalid YAML frontmatter: {exc}") from exc

    meta: dict[str, Any] = dict(post.metadata) if post.metadata else {}
    raw_type = meta.get("type")
    doc_type = raw_type.strip() if isinstance(raw_type, str) and raw_type.strip() else None

    if require_type and doc_type is None:
        raise MissingTypeError(f"{rel_path!r} is missing a non-empty `type` field")

    extra = {k: v for k, v in meta.items() if k not in KNOWN_FIELDS}
    title = _opt_str(meta.get("title")) or _extract_h1_title(post.content)

    return Document(
        id=derive_id(rel_path),
        rel_path=_normalize_path(rel_path),
        bundle=bundle,
        doc_type=doc_type,
        title=title,
        description=_opt_str(meta.get("description")),
        resource=_opt_str(meta.get("resource")),
        timestamp=_coerce_timestamp(meta.get("timestamp")),
        tags=normalize_tags(meta.get("tags")),
        body=post.content,
        extra=extra,
    )
