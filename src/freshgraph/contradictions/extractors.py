"""Deterministic claim extractors for units, semver, lifecycle dates, and policy polarity."""

from __future__ import annotations

import datetime as dt
import math
import re

from packaging.version import InvalidVersion, Version

from freshgraph.models import Claim, Document

_FENCE_RE = re.compile(r"^\s*(`{3,}|~{3,})")
_MD_DECORATION_RE = re.compile(r"[*_`]+")
_WORD_RE = re.compile(r"[a-z0-9_]+")

_SUBJECT_STOPWORDS = frozenset(
    {
        "the",
        "a",
        "an",
        "is",
        "are",
        "was",
        "were",
        "be",
        "been",
        "should",
        "will",
        "can",
        "may",
        "for",
        "of",
        "on",
        "in",
        "to",
        "with",
        "and",
        "or",
        "as",
        "by",
        "at",
        "our",
        "your",
        "this",
        "that",
        "we",
        "it",
        "use",
        "uses",
        "using",
        "set",
        "runs",
        "requires",
        "require",
        "default",
    }
)

# Unit normalization multipliers -> base unit per family.
_UNIT_TABLE: dict[str, tuple[str, float]] = {
    "ms": ("time_s", 0.001),
    "millisecond": ("time_s", 0.001),
    "milliseconds": ("time_s", 0.001),
    "s": ("time_s", 1.0),
    "sec": ("time_s", 1.0),
    "secs": ("time_s", 1.0),
    "second": ("time_s", 1.0),
    "seconds": ("time_s", 1.0),
    "min": ("time_s", 60.0),
    "mins": ("time_s", 60.0),
    "minute": ("time_s", 60.0),
    "minutes": ("time_s", 60.0),
    "h": ("time_s", 3600.0),
    "hr": ("time_s", 3600.0),
    "hrs": ("time_s", 3600.0),
    "hour": ("time_s", 3600.0),
    "hours": ("time_s", 3600.0),
    "d": ("time_s", 86400.0),
    "day": ("time_s", 86400.0),
    "days": ("time_s", 86400.0),
    "b": ("bytes", 1.0),
    "byte": ("bytes", 1.0),
    "bytes": ("bytes", 1.0),
    "kb": ("bytes", 1_000.0),
    "mb": ("bytes", 1_000_000.0),
    "gb": ("bytes", 1_000_000_000.0),
    "tb": ("bytes", 1_000_000_000_000.0),
    "kib": ("bytes", 1024.0),
    "mib": ("bytes", 1024.0**2),
    "gib": ("bytes", 1024.0**3),
    "tib": ("bytes", 1024.0**4),
    "%": ("percent", 1.0),
    "percent": ("percent", 1.0),
    "usd": ("usd", 1.0),
    "$": ("usd", 1.0),
}

_UNIT_ALT = "|".join(
    sorted((re.escape(u) for u in _UNIT_TABLE if u != "$"), key=len, reverse=True)
)
_QTY_RE = re.compile(
    rf"(?P<curr>\$)\s*(?P<cnum>\d+(?:\.\d+)?)"
    rf"|(?<![.\w-])(?P<num>\d+(?:\.\d+)?)\s*(?P<unit>{_UNIT_ALT})(?!\w)",
    re.IGNORECASE,
)

_VER_RE = re.compile(
    r"\b(?P<product>[A-Za-z][A-Za-z0-9._-]{1,30})\s+v?(?P<ver>\d+\.\d+(?:\.\d+)?)\b"
)
_NON_PRODUCTS = frozenset(
    {
        "version",
        "v",
        "section",
        "step",
        "phase",
        "chapter",
        "table",
        "figure",
        "line",
        "rfc",
        "http",
        "port",
        "release",
        "tier",
    }
)
_MIGRATION_PREFIX_RE = re.compile(
    r"(?:upgraded\s+from|migrated\s+from|replaced|formerly|previously|from)\s+$",
    re.IGNORECASE,
)

_LIFECYCLE_RE = re.compile(
    r"\b(?:deprecated|removed|eol|end[- ]of[- ]life|sunset|retired|"
    r"launched|released|effective|deadline|expires)\b",
    re.IGNORECASE,
)
_MONTHS = {
    "january": 1,
    "jan": 1,
    "february": 2,
    "feb": 2,
    "march": 3,
    "mar": 3,
    "april": 4,
    "apr": 4,
    "may": 5,
    "june": 6,
    "jun": 6,
    "july": 7,
    "jul": 7,
    "august": 8,
    "aug": 8,
    "september": 9,
    "sep": 9,
    "sept": 9,
    "october": 10,
    "oct": 10,
    "november": 11,
    "nov": 11,
    "december": 12,
    "dec": 12,
}
_MONTH_ALT = "|".join(sorted(_MONTHS, key=len, reverse=True))
_ISO_DATE_RE = re.compile(r"\b(\d{4})-(\d{2})-(\d{2})\b")
_TEXT_DATE_RE = re.compile(
    rf"\b(?P<month>{_MONTH_ALT})\s+(?:(?P<day>\d{{1,2}}),?\s+)?(?P<year>\d{{4}})\b",
    re.IGNORECASE,
)

_DENY_PHRASES = (
    "must not",
    "not required",
    "not supported",
    "never",
    "forbidden",
    "prohibited",
    "optional",
    "disabled",
    "unsupported",
    "false",
)
_ALLOW_PHRASES = (
    "must",
    "required",
    "mandatory",
    "always",
    "enabled",
    "supported",
    "true",
)
_POLICY_ALT = "|".join(
    sorted((re.escape(p) for p in (*_DENY_PHRASES, *_ALLOW_PHRASES)), key=len, reverse=True)
)
_POLICY_RE = re.compile(rf"\b(?P<pol>{_POLICY_ALT})\b", re.IGNORECASE)


def _lines_outside_fences(body: str) -> list[tuple[int, str]]:
    """Return `(1_based_line_no, line)` tuples excluding fenced code blocks."""
    out: list[tuple[int, str]] = []
    fence_char: str | None = None
    fence_len = 0

    for idx, line in enumerate(body.splitlines(), start=1):
        match = _FENCE_RE.match(line)
        if match:
            marker = match.group(1)
            if fence_char is None:
                fence_char = marker[0]
                fence_len = len(marker)
                continue
            if marker[0] == fence_char and len(marker) >= fence_len:
                fence_char = None
                fence_len = 0
                continue
        if fence_char is None:
            out.append((idx, line))
    return out


def _normalize_subject(prefix: str, *, max_tokens: int = 3) -> str:
    cleaned = _MD_DECORATION_RE.sub(" ", prefix).lower()
    # Keep the most recent clause after sentence/punctuation breaks.
    clause = re.split(r"[.!?;|]", cleaned)[-1]
    tokens = [
        t for t in _WORD_RE.findall(clause) if t not in _SUBJECT_STOPWORDS and not t.isdigit()
    ]
    if not tokens:
        return ""
    return " ".join(tokens[-max_tokens:])


def extract_quantity_claims(doc: Document) -> list[Claim]:
    """Extract unit-normalized numeric claims."""
    claims: list[Claim] = []
    for line_no, line in _lines_outside_fences(doc.body):
        for match in _QTY_RE.finditer(line):
            if match.group("curr") is not None:
                num_val = float(match.group("cnum"))
                unit_key = "$"
                raw_val = f"${match.group('cnum')}"
            else:
                num_val = float(match.group("num"))
                unit_raw = match.group("unit")
                unit_key = unit_raw.lower()
                raw_val = f"{match.group('num')} {unit_raw}"

            family, mult = _UNIT_TABLE[unit_key]
            subject = _normalize_subject(line[: match.start()])
            if not subject:
                continue
            norm_val = num_val * mult
            claims.append(
                Claim(
                    doc_id=doc.id,
                    kind="quantity",
                    subject=subject,
                    normalized_value=f"{norm_val:g}",
                    raw_value=raw_val,
                    unit_family=family,
                    numeric_value=norm_val,
                    snippet=line.strip(),
                    line_no=line_no,
                )
            )
    return claims


def extract_version_claims(doc: Document) -> list[Claim]:
    """Extract `<Product> X.Y[.Z]` semver claims while skipping migration history notes."""
    claims: list[Claim] = []
    for line_no, line in _lines_outside_fences(doc.body):
        for match in _VER_RE.finditer(line):
            product = match.group("product").lower()
            if product in _NON_PRODUCTS:
                continue
            prefix = line[: match.start()]
            if _MIGRATION_PREFIX_RE.search(prefix):
                continue
            ver_raw = match.group("ver")
            try:
                ver_obj = Version(ver_raw)
            except InvalidVersion:
                continue
            claims.append(
                Claim(
                    doc_id=doc.id,
                    kind="version",
                    subject=product,
                    normalized_value=str(ver_obj),
                    raw_value=f"{match.group('product')} {ver_raw}",
                    snippet=line.strip(),
                    line_no=line_no,
                )
            )
    return claims


def extract_date_claims(doc: Document) -> list[Claim]:
    """Extract lifecycle-scoped dates (`YYYY-MM-DD` or `Month [DD,] YYYY`)."""
    claims: list[Claim] = []
    for line_no, line in _lines_outside_fences(doc.body):
        kw_match = _LIFECYCLE_RE.search(line)
        if not kw_match:
            continue
        subject = _normalize_subject(line[: kw_match.start()])
        if not subject:
            subject = _normalize_subject(line)
        if not subject:
            continue

        iso_match = _ISO_DATE_RE.search(line)
        if iso_match:
            try:
                parsed = dt.date(
                    int(iso_match.group(1)),
                    int(iso_match.group(2)),
                    int(iso_match.group(3)),
                )
            except ValueError:
                parsed = None
            if parsed is not None:
                claims.append(
                    Claim(
                        doc_id=doc.id,
                        kind="date",
                        subject=subject,
                        normalized_value=f"{parsed.isoformat()}|day",
                        raw_value=iso_match.group(0),
                        snippet=line.strip(),
                        line_no=line_no,
                    )
                )
                continue

        txt_match = _TEXT_DATE_RE.search(line)
        if txt_match:
            month_num = _MONTHS[txt_match.group("month").lower()]
            year_num = int(txt_match.group("year"))
            day_str = txt_match.group("day")
            if day_str is not None:
                try:
                    parsed = dt.date(year_num, month_num, int(day_str))
                    norm = f"{parsed.isoformat()}|day"
                except ValueError:
                    continue
            else:
                norm = f"{year_num:04d}-{month_num:02d}|month"
            claims.append(
                Claim(
                    doc_id=doc.id,
                    kind="date",
                    subject=subject,
                    normalized_value=norm,
                    raw_value=txt_match.group(0),
                    snippet=line.strip(),
                    line_no=line_no,
                )
            )
    return claims


def extract_policy_claims(doc: Document) -> list[Claim]:
    """Extract boolean/requirement polarity claims."""
    claims: list[Claim] = []
    deny_set = set(_DENY_PHRASES)
    for line_no, line in _lines_outside_fences(doc.body):
        for match in _POLICY_RE.finditer(line):
            phrase = re.sub(r"\s+", " ", match.group("pol").lower())
            polarity = "deny" if phrase in deny_set else "allow"
            subject = _normalize_subject(line[: match.start()])
            if not subject:
                continue
            claims.append(
                Claim(
                    doc_id=doc.id,
                    kind="policy",
                    subject=subject,
                    normalized_value=polarity,
                    raw_value=match.group("pol"),
                    snippet=line.strip(),
                    line_no=line_no,
                )
            )
    return claims


def extract_claims(doc: Document) -> list[Claim]:
    """Extract all deterministic claim types from a single document."""
    return [
        *extract_quantity_claims(doc),
        *extract_version_claims(doc),
        *extract_date_claims(doc),
        *extract_policy_claims(doc),
    ]


def _claims_conflict(a: Claim, b: Claim) -> tuple[bool, float, str]:
    if a.kind != b.kind or a.subject != b.subject:
        return False, 0.0, ""

    if a.kind == "quantity":
        if a.unit_family != b.unit_family:
            return False, 0.0, ""
        if a.numeric_value is None or b.numeric_value is None:
            return False, 0.0, ""
        if math.isclose(a.numeric_value, b.numeric_value, rel_tol=1e-4, abs_tol=1e-9):
            return False, 0.0, ""
        return (
            True,
            0.95,
            f"{a.subject}: {a.raw_value} ({a.normalized_value}) != "
            f"{b.raw_value} ({b.normalized_value})",
        )

    if a.kind == "version":
        if a.normalized_value == b.normalized_value:
            return False, 0.0, ""
        return (
            True,
            0.90,
            f"version mismatch for {a.subject}: {a.normalized_value} vs {b.normalized_value}",
        )

    if a.kind == "date":
        val_a, gran_a = a.normalized_value.split("|", 1)
        val_b, gran_b = b.normalized_value.split("|", 1)
        if gran_a == "day" and gran_b == "day":
            if val_a == val_b:
                return False, 0.0, ""
            return True, 0.90, f"date mismatch for {a.subject}: {val_a} vs {val_b}"
        if val_a[:7] == val_b[:7]:
            return False, 0.0, ""
        return True, 0.85, f"date mismatch for {a.subject}: {a.raw_value} vs {b.raw_value}"

    if a.kind == "policy":
        if a.normalized_value == b.normalized_value:
            return False, 0.0, ""
        return (
            True,
            0.80,
            f"policy polarity flip for {a.subject}: {a.raw_value!r} vs {b.raw_value!r}",
        )

    return False, 0.0, ""


def compare_doc_claims(
    claims_a: list[Claim],
    claims_b: list[Claim],
) -> list[tuple[Claim, Claim, float, str]]:
    """Compare two documents' claims and return unique conflicting `(a, b, conf, reason)` tuples."""
    conflicts: list[tuple[Claim, Claim, float, str]] = []
    seen_keys: set[tuple[str, str, str, str]] = set()

    for ca in claims_a:
        for cb in claims_b:
            is_conflict, confidence, explanation = _claims_conflict(ca, cb)
            if not is_conflict:
                continue
            dedup_key = (ca.kind, ca.subject, ca.normalized_value, cb.normalized_value)
            if dedup_key in seen_keys:
                continue
            seen_keys.add(dedup_key)
            conflicts.append((ca, cb, confidence, explanation))

    return conflicts
