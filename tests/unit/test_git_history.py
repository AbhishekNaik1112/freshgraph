"""Unit and temp-repo tests for batched git history extraction."""

from __future__ import annotations

import datetime as dt
import os
import shutil
import subprocess
from pathlib import Path

from freshgraph.git_history import extract_git_history, extract_mtime_only


def _run_git(
    cwd: Path,
    *args: str,
    author: str = "Alice",
    email: str = "alice@example.com",
    iso_date: str | None = None,
) -> None:
    env = os.environ.copy()
    env["GIT_AUTHOR_NAME"] = author
    env["GIT_AUTHOR_EMAIL"] = email
    env["GIT_COMMITTER_NAME"] = author
    env["GIT_COMMITTER_EMAIL"] = email
    if iso_date is not None:
        env["GIT_AUTHOR_DATE"] = iso_date
        env["GIT_COMMITTER_DATE"] = iso_date
    subprocess.run(
        ["git", "-C", str(cwd), *args],
        check=True,
        capture_output=True,
        text=True,
        env=env,
    )


def _init_repo(repo: Path) -> None:
    subprocess.run(["git", "init", str(repo)], check=True, capture_output=True, text=True)
    _run_git(repo, "config", "user.name", "Alice")
    _run_git(repo, "config", "user.email", "alice@example.com")


def test_extract_git_history_tracks_first_last_commit_count_and_authors(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _init_repo(repo)
    guide = repo / "docs" / "guide.md"
    guide.parent.mkdir(parents=True)

    guide.write_text("# v1\n", encoding="utf-8")
    _run_git(repo, "add", "docs/guide.md")
    _run_git(repo, "commit", "-m", "init", author="Alice", iso_date="2026-01-10T10:00:00+00:00")

    guide.write_text("# v2\n", encoding="utf-8")
    _run_git(repo, "add", "docs/guide.md")
    _run_git(
        repo,
        "commit",
        "-m",
        "update",
        author="Bob",
        email="bob@example.com",
        iso_date="2026-06-15T14:30:00+00:00",
    )

    stats = extract_git_history(repo, ["docs/guide.md"])

    entry = stats["docs/guide.md"]
    assert entry.source == "git"
    assert entry.is_shallow is False
    assert entry.commit_count == 2
    assert entry.first_commit_at == dt.datetime(2026, 1, 10, 10, 0, tzinfo=dt.UTC)
    assert entry.last_commit_at == dt.datetime(2026, 6, 15, 14, 30, tzinfo=dt.UTC)
    assert set(entry.authors) == {"Alice", "Bob"}


def test_extract_git_history_handles_subdirectory_root_prefix(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _init_repo(repo)
    doc = repo / "docs" / "a.md"
    doc.parent.mkdir(parents=True)
    doc.write_text("# A\n", encoding="utf-8")
    _run_git(repo, "add", "docs/a.md")
    _run_git(repo, "commit", "-m", "add a", iso_date="2026-03-01T09:00:00+00:00")

    stats = extract_git_history(repo / "docs", ["a.md"])

    entry = stats["a.md"]
    assert entry.source == "git"
    assert entry.commit_count == 1
    assert entry.last_commit_at == dt.datetime(2026, 3, 1, 9, 0, tzinfo=dt.UTC)


def test_extract_git_history_falls_back_to_mtime_for_untracked_file(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _init_repo(repo)
    tracked = repo / "tracked.md"
    tracked.write_text("# Tracked\n", encoding="utf-8")
    _run_git(repo, "add", "tracked.md")
    _run_git(repo, "commit", "-m", "init", iso_date="2026-04-01T00:00:00+00:00")

    untracked = repo / "draft.md"
    untracked.write_text("# Draft\n", encoding="utf-8")

    stats = extract_git_history(repo, ["tracked.md", "draft.md"])

    assert stats["tracked.md"].source == "git"
    assert stats["draft.md"].source == "mtime"
    assert stats["draft.md"].commit_count == 0
    assert stats["draft.md"].last_commit_at is not None
    assert stats["draft.md"].last_commit_at.tzinfo is dt.UTC


def test_extract_git_history_falls_back_to_mtime_for_non_git_directory(tmp_path: Path) -> None:
    note = tmp_path / "note.md"
    note.write_text("# Note\n", encoding="utf-8")

    stats = extract_git_history(tmp_path, ["note.md"])

    entry = stats["note.md"]
    assert entry.source == "mtime"
    assert entry.commit_count == 0
    assert entry.last_commit_at is not None
    assert entry.last_commit_at.tzinfo is dt.UTC


def test_extract_git_history_respects_use_git_false(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _init_repo(repo)
    doc = repo / "a.md"
    doc.write_text("# A\n", encoding="utf-8")
    _run_git(repo, "add", "a.md")
    _run_git(repo, "commit", "-m", "init", iso_date="2026-02-01T00:00:00+00:00")

    stats = extract_git_history(repo, ["a.md"], use_git=False)

    assert stats["a.md"].source == "mtime"
    assert stats["a.md"].commit_count == 0


def test_extract_git_history_handles_empty_git_repo_with_zero_commits(tmp_path: Path) -> None:
    repo = tmp_path / "empty_repo"
    repo.mkdir()
    _init_repo(repo)
    doc = repo / "uncommitted.md"
    doc.write_text("# Empty repo\n", encoding="utf-8")

    stats = extract_git_history(repo, ["uncommitted.md"])

    assert stats["uncommitted.md"].source == "mtime"
    assert stats["uncommitted.md"].commit_count == 0
    assert stats["uncommitted.md"].last_commit_at is not None


def test_extract_git_history_detects_shallow_clone(tmp_path: Path) -> None:
    shallow = tmp_path / "shallow"
    shallow.mkdir()
    _init_repo(shallow)
    doc = shallow / "doc.md"
    doc.write_text("# v1\n", encoding="utf-8")
    _run_git(shallow, "add", "doc.md")
    _run_git(shallow, "commit", "-m", "c1", iso_date="2026-01-01T00:00:00+00:00")
    doc.write_text("# v2\n", encoding="utf-8")
    _run_git(shallow, "add", "doc.md")
    _run_git(shallow, "commit", "-m", "c2", iso_date="2026-05-01T00:00:00+00:00")

    head_sha = subprocess.run(
        ["git", "-C", str(shallow), "rev-parse", "HEAD"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    (shallow / ".git" / "shallow").write_text(f"{head_sha}\n", encoding="utf-8")

    stats = extract_git_history(shallow, ["doc.md"])

    entry = stats["doc.md"]
    assert entry.source == "git"
    assert entry.is_shallow is True
    assert entry.commit_count == 1
    assert entry.last_commit_at == dt.datetime(2026, 5, 1, 0, 0, tzinfo=dt.UTC)


def test_extract_git_history_leaves_no_open_handles_on_windows_cleanup(tmp_path: Path) -> None:
    repo = tmp_path / "cleanup_repo"
    repo.mkdir()
    _init_repo(repo)
    doc = repo / "doc.md"
    doc.write_text("# Cleanup\n", encoding="utf-8")
    _run_git(repo, "add", "doc.md")
    _run_git(repo, "commit", "-m", "init", iso_date="2026-05-01T00:00:00+00:00")

    _ = extract_git_history(repo, ["doc.md"])

    def _handle_readonly(func: object, path: str, exc_info: object) -> None:
        os.chmod(path, 0o700)
        if callable(func):
            func(path)

    shutil.rmtree(repo, onerror=_handle_readonly)
    assert not repo.exists()


def test_extract_mtime_only_with_none_root_returns_none_source() -> None:
    stats = extract_mtime_only(None, ["./a.md", "sub\\b.md"])

    assert stats["a.md"].source == "none"
    assert stats["a.md"].last_commit_at is None
    assert stats["a.md"].commit_count == 0
    assert stats["sub/b.md"].source == "none"
