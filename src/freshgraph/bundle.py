"""Read Markdown/OKF bundle files from a directory or hardened zip archive.

Ported from Knowledge Atlas (`app/bundle.py`) with ignored directory pruning for repo scans.
"""

from __future__ import annotations

import io
import os
import zipfile
from pathlib import Path, PurePosixPath

from freshgraph.models import BundleEntry

MAX_ZIP_FILES = 500
MAX_ZIP_UNCOMPRESSED_BYTES = 20 * 1024 * 1024  # 20 MB

IGNORED_DIRS: frozenset[str] = frozenset(
    {
        ".git",
        ".venv",
        "venv",
        "node_modules",
        "__pycache__",
        ".mypy_cache",
        ".pytest_cache",
        ".ruff_cache",
        ".freshgraph",
    }
)


class BundleReadError(ValueError):
    """Raised when a bundle directory or zip cannot be read or decoded."""


def read_dir(dir_path: str | Path) -> tuple[str, list[BundleEntry]]:
    """Return `(bundle_name, entries)` for every `.md` under `dir_path`.

    Skips VCS/virtualenv/dependency directories in `IGNORED_DIRS`.
    Raises `BundleReadError` if `dir_path` is not a directory or contains invalid UTF-8.
    """
    root = Path(dir_path)
    if not root.is_dir():
        raise BundleReadError(f"not a directory: {dir_path}")

    md_files: list[Path] = []
    for current, dirs, files in os.walk(root):
        dirs[:] = sorted(d for d in dirs if d not in IGNORED_DIRS)
        for name in sorted(files):
            if name.lower().endswith(".md"):
                md_files.append(Path(current) / name)

    md_files.sort(key=lambda p: p.relative_to(root).as_posix())
    try:
        entries = [
            BundleEntry(p.relative_to(root).as_posix(), p.read_text(encoding="utf-8"))
            for p in md_files
        ]
    except UnicodeDecodeError as exc:
        raise BundleReadError(f"invalid UTF-8 encoding in bundle: {exc}") from exc
    return root.name, entries


def read_zip(data: bytes) -> list[BundleEntry]:
    """Read `.md` entries from zip bytes with file-count, byte-size, and path-traversal guards."""
    entries: list[BundleEntry] = []
    total_bytes = 0
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            infos = [i for i in sorted(zf.infolist(), key=lambda x: x.filename) if not i.is_dir()]
            if len(infos) > MAX_ZIP_FILES:
                raise BundleReadError(f"zip contains too many files (max {MAX_ZIP_FILES})")
            for info in infos:
                name = info.filename
                normalized = name.replace("\\", "/")
                if name.startswith(("/", "\\")) or ".." in PurePosixPath(normalized).parts:
                    raise BundleReadError(f"unsafe zip entry path: {name}")
                total_bytes += info.file_size
                if total_bytes > MAX_ZIP_UNCOMPRESSED_BYTES:
                    raise BundleReadError("zip uncompressed size exceeds limit")
                if not name.lower().endswith(".md"):
                    continue
                raw = zf.read(name)
                if len(raw) > MAX_ZIP_UNCOMPRESSED_BYTES:
                    raise BundleReadError("zip entry size exceeds limit")
                entries.append(BundleEntry(name.replace("\\", "/"), raw.decode("utf-8")))
    except (zipfile.BadZipFile, UnicodeDecodeError) as exc:
        raise BundleReadError(f"invalid zip bundle: {exc}") from exc
    return entries
