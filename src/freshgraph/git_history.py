"""Batched subprocess git history extractor with mtime and non-git fallbacks."""

from __future__ import annotations

import datetime as dt
import subprocess
from collections.abc import Iterable
from pathlib import Path

from freshgraph.models import GitFileStats


def _normalize_rel_path(rel_path: str) -> str:
    p = rel_path.replace("\\", "/").strip()
    if p.startswith("./"):
        p = p[2:]
    return p.lstrip("/")


def _run_git_cmd(
    root: Path, *args: str, timeout: int = 30
) -> subprocess.CompletedProcess[str] | None:
    try:
        return subprocess.run(
            ["git", "-C", str(root), *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
        )
    except (FileNotFoundError, OSError, subprocess.TimeoutExpired):
        return None


def is_git_repo(root: Path) -> bool:
    """Return True if `root` resides inside a git working tree."""
    if not root.is_dir():
        return False
    res = _run_git_cmd(root, "rev-parse", "--is-inside-work-tree", timeout=10)
    return res is not None and res.returncode == 0 and res.stdout.strip() == "true"


def is_shallow_repo(root: Path) -> bool:
    """Return True if `root` is a shallow git clone."""
    res = _run_git_cmd(root, "rev-parse", "--is-shallow-repository", timeout=10)
    return res is not None and res.returncode == 0 and res.stdout.strip() == "true"


def extract_mtime_only(root: Path | None, rel_paths: Iterable[str]) -> dict[str, GitFileStats]:
    """Build `GitFileStats` from filesystem mtime (or `'none'` when `root` is absent)."""
    results: dict[str, GitFileStats] = {}
    for raw in rel_paths:
        norm = _normalize_rel_path(raw)
        if norm in results:
            continue
        if root is not None:
            candidate = root / norm
            if candidate.is_file():
                mtime = dt.datetime.fromtimestamp(candidate.stat().st_mtime, tz=dt.UTC)
                results[norm] = GitFileStats(
                    rel_path=norm,
                    last_commit_at=mtime,
                    first_commit_at=mtime,
                    commit_count=0,
                    authors=(),
                    source="mtime",
                    is_shallow=False,
                )
                continue
        results[norm] = GitFileStats(
            rel_path=norm,
            last_commit_at=None,
            first_commit_at=None,
            commit_count=0,
            authors=(),
            source="none",
            is_shallow=False,
        )
    return results


def _parse_iso_utc(raw: str) -> dt.datetime | None:
    text = raw.strip()
    if not text:
        return None
    try:
        parsed = dt.datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=dt.UTC)
    return parsed.astimezone(dt.UTC)


def extract_git_history(
    root: Path,
    rel_paths: Iterable[str],
    *,
    use_git: bool = True,
) -> dict[str, GitFileStats]:
    """Extract per-file git commit stats in a single batched `git log` call.

    Falls back gracefully to `extract_mtime_only` when `use_git=False`, when `root`
    is not a git repo, when the repo has 0 commits, or for untracked files.
    """
    targets = list(dict.fromkeys(_normalize_rel_path(p) for p in rel_paths))
    if not targets:
        return {}
    if not use_git or not is_git_repo(root):
        return extract_mtime_only(root, targets)

    prefix_res = _run_git_cmd(root, "rev-parse", "--show-prefix", timeout=10)
    prefix = prefix_res.stdout.strip() if prefix_res and prefix_res.returncode == 0 else ""

    log_res = _run_git_cmd(
        root,
        "-c",
        "core.quotepath=false",
        "log",
        "--format=%x1e%aI%x1f%an",
        "--name-only",
        "--",
        ".",
        timeout=30,
    )
    if log_res is None or log_res.returncode != 0:
        return extract_mtime_only(root, targets)

    target_set = set(targets)
    commits: dict[str, int] = dict.fromkeys(targets, 0)
    first_at: dict[str, dt.datetime] = {}
    last_at: dict[str, dt.datetime] = {}
    authors: dict[str, list[str]] = {t: [] for t in targets}

    for record in log_res.stdout.split("\x1e"):
        record = record.strip()
        if not record:
            continue
        lines = record.splitlines()
        header = lines[0]
        if "\x1f" not in header:
            continue
        iso_str, author = header.split("\x1f", 1)
        ts = _parse_iso_utc(iso_str)
        if ts is None:
            continue
        author_clean = author.strip()

        seen_in_commit: set[str] = set()
        for raw_file in lines[1:]:
            fpath = raw_file.strip().replace("\\", "/")
            if not fpath:
                continue
            if prefix:
                if not fpath.startswith(prefix):
                    continue
                rel = fpath[len(prefix) :]
            else:
                rel = fpath
            if rel not in target_set or rel in seen_in_commit:
                continue
            seen_in_commit.add(rel)
            commits[rel] += 1
            if rel not in last_at or ts > last_at[rel]:
                last_at[rel] = ts
            if rel not in first_at or ts < first_at[rel]:
                first_at[rel] = ts
            if author_clean and author_clean not in authors[rel]:
                authors[rel].append(author_clean)

    shallow = is_shallow_repo(root)
    fallback = extract_mtime_only(root, [t for t in targets if commits[t] == 0])

    out: dict[str, GitFileStats] = {}
    for rel in targets:
        if commits[rel] > 0:
            out[rel] = GitFileStats(
                rel_path=rel,
                last_commit_at=last_at[rel],
                first_commit_at=first_at[rel],
                commit_count=commits[rel],
                authors=tuple(authors[rel]),
                source="git",
                is_shallow=shallow,
            )
        else:
            out[rel] = fallback[rel]
    return out
