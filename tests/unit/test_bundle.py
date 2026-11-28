"""Unit tests for directory and zip bundle readers."""

from __future__ import annotations

import io
import zipfile
from pathlib import Path

import pytest

from freshgraph.bundle import (
    MAX_ZIP_FILES,
    MAX_ZIP_UNCOMPRESSED_BYTES,
    BundleReadError,
    read_dir,
    read_zip,
)


def test_read_dir_happy_path_and_ignores_vendor_dirs(tmp_path: Path) -> None:
    (tmp_path / "a.md").write_text("# A", encoding="utf-8")
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "b.md").write_text("# B", encoding="utf-8")
    (tmp_path / "ignore.txt").write_text("not markdown", encoding="utf-8")

    for ignored in (".git", ".venv", "node_modules", ".freshgraph"):
        d = tmp_path / ignored
        d.mkdir()
        (d / "noise.md").write_text("# Noise", encoding="utf-8")

    name, entries = read_dir(tmp_path)
    assert name == tmp_path.name
    assert [e.rel_path for e in entries] == ["a.md", "sub/b.md"]


def test_read_dir_non_directory_raises(tmp_path: Path) -> None:
    f = tmp_path / "file.md"
    f.write_text("# Hi", encoding="utf-8")
    with pytest.raises(BundleReadError, match="not a directory"):
        read_dir(f)


def test_read_dir_invalid_utf8_raises(tmp_path: Path) -> None:
    (tmp_path / "bad.md").write_bytes(b"\xff\xfe\x00\x00")
    with pytest.raises(BundleReadError, match="UTF-8"):
        read_dir(tmp_path)


def _make_zip(files: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, data in files.items():
            zf.writestr(name, data)
    return buf.getvalue()


def test_read_zip_happy_path() -> None:
    data = _make_zip({"docs/a.md": b"# A", "docs/pic.png": b"\x89PNG", "b.md": b"# B"})
    entries = read_zip(data)
    assert [(e.rel_path, e.text) for e in entries] == [("b.md", "# B"), ("docs/a.md", "# A")]


def test_read_zip_bad_zip_raises() -> None:
    with pytest.raises(BundleReadError, match="invalid zip"):
        read_zip(b"not a zip")


@pytest.mark.parametrize("bad_name", ["../escape.md", "/abs.md", "\\win.md"])
def test_read_zip_rejects_path_traversal(bad_name: str) -> None:
    data = _make_zip({bad_name: b"# Bad"})
    with pytest.raises(BundleReadError, match="unsafe zip entry path"):
        read_zip(data)


def test_read_zip_rejects_too_many_files() -> None:
    files = {f"f{i}.md": b"x" for i in range(MAX_ZIP_FILES + 1)}
    with pytest.raises(BundleReadError, match="too many files"):
        read_zip(_make_zip(files))


def test_read_zip_rejects_excessive_uncompressed_size() -> None:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("big.md", b"a" * (MAX_ZIP_UNCOMPRESSED_BYTES + 1))
    with pytest.raises(BundleReadError, match="exceeds limit"):
        read_zip(buf.getvalue())
