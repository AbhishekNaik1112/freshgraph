"""Unit and local-HTTP tests for the Knowledge Atlas /export.zip bridge."""

from __future__ import annotations

import datetime as dt
import io
import json
import os
import subprocess
import sys
import threading
import zipfile
from collections.abc import Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from freshgraph.adapters.atlas import AtlasFetchError, build_export_url, fetch_atlas_bundle
from freshgraph.audit import audit_atlas

NOW = dt.datetime(2026, 11, 28, 0, 0, tzinfo=dt.UTC)


def _build_atlas_zip() -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            "api/timeout-v2.md",
            "---\n"
            "type: Runbook\n"
            "title: Gateway Timeout v2\n"
            "timestamp: '2026-11-20T00:00:00+00:00'\n"
            "tags:\n- gateway\n---\n\n"
            "Request timeout is 30s.\n",
        )
        zf.writestr(
            "api/timeout-v1.md",
            "---\n"
            "type: Runbook\n"
            "title: Gateway Timeout v1\n"
            "timestamp: '2025-01-01T00:00:00+00:00'\n"
            "status: deprecated\n"
            "tags:\n- gateway\n---\n\n"
            "Request timeout is 5000ms.\n",
        )
    return buf.getvalue()


@contextmanager
def _atlas_server(
    *,
    expected_token: str | None = None,
    payload: bytes | None = None,
) -> Iterator[tuple[str, list[str]]]:
    seen_paths: list[str] = []
    zip_bytes = payload if payload is not None else _build_atlas_zip()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            seen_paths.append(self.path)
            if expected_token is not None:
                auth = self.headers.get("Authorization", "")
                if auth != f"Bearer {expected_token}":
                    self.send_response(401)
                    self.end_headers()
                    self.wfile.write(b"unauthorized")
                    return
            self.send_response(200)
            self.send_header("Content-Type", "application/zip")
            self.send_header("Content-Length", str(len(zip_bytes)))
            self.end_headers()
            self.wfile.write(zip_bytes)

        def log_message(self, format: str, *args: object) -> None:
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        host, port = server.server_address
        yield f"http://{host}:{port}", seen_paths
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_build_export_url_normalizes_base_bundle_and_rejects_bad_schemes() -> None:
    assert (
        build_export_url("https://atlas.example.com", bundle="mcp")
        == "https://atlas.example.com/export.zip?bundle=mcp"
    )
    assert (
        build_export_url("https://atlas.example.com/export.zip/", bundle=None)
        == "https://atlas.example.com/export.zip"
    )

    with pytest.raises(AtlasFetchError, match="scheme"):
        build_export_url("file:///etc/passwd")

    with pytest.raises(AtlasFetchError, match="scheme"):
        build_export_url("ftp://atlas.example.com")


def test_fetch_atlas_bundle_roundtrip_and_bearer_auth_over_local_http() -> None:
    with _atlas_server(expected_token="secret-token") as (url, seen_paths):
        bundle_name, entries = fetch_atlas_bundle(url, bundle="mcp", token="secret-token")
        assert bundle_name == "mcp"
        assert [e.rel_path for e in entries] == ["api/timeout-v1.md", "api/timeout-v2.md"]
        assert seen_paths == ["/export.zip?bundle=mcp"]

        with pytest.raises(AtlasFetchError, match="401"):
            fetch_atlas_bundle(url, bundle="mcp", token="wrong-token")


def test_fetch_atlas_bundle_rejects_oversized_response() -> None:
    oversized = b"X" * 2048
    with _atlas_server(payload=oversized) as (url, _), pytest.raises(
        AtlasFetchError, match="size limit"
    ):
        fetch_atlas_bundle(url, max_bytes=1024)


def test_audit_atlas_and_cli_atlas_url_end_to_end(tmp_path: Path) -> None:
    with _atlas_server(expected_token="secret-token") as (url, _):
        report = audit_atlas(url, bundle="mcp", token="secret-token", now=NOW)
        assert report.bundle_name == "mcp"
        assert report.doc_count == 2
        assert len(report.contradictions) == 1
        assert report.staleness[0].doc_id == "api/timeout-v1"

        env = os.environ.copy()
        env["FRESHGRAPH_ATLAS_TOKEN"] = "secret-token"
        res = subprocess.run(
            [
                sys.executable,
                "-m",
                "freshgraph.cli",
                "check",
                "--atlas-url",
                url,
                "--atlas-bundle",
                "mcp",
                "--format",
                "json",
                "--fail-on",
                "none",
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            env=env,
            timeout=30,
            check=False,
        )
        assert res.returncode == 0
        payload = json.loads(res.stdout)
        assert payload["bundle_name"] == "mcp"
        assert payload["doc_count"] == 2
        assert payload["summary"]["contradictions"] == 1

    # Validate mutually exclusive target / --atlas-url errors
    missing = subprocess.run(
        [sys.executable, "-m", "freshgraph.cli", "check"],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert missing.returncode == 2

    both = subprocess.run(
        [
            sys.executable,
            "-m",
            "freshgraph.cli",
            "check",
            str(tmp_path),
            "--atlas-url",
            "http://127.0.0.1:9999",
        ],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert both.returncode == 2
