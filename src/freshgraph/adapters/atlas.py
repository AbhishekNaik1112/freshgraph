"""Zero-dependency HTTP adapter for Knowledge Atlas's `GET /export.zip` endpoint."""

from __future__ import annotations

import urllib.error
import urllib.parse
import urllib.request

from freshgraph import __version__
from freshgraph.bundle import MAX_ZIP_UNCOMPRESSED_BYTES, BundleReadError, read_zip
from freshgraph.models import BundleEntry


class AtlasFetchError(BundleReadError):
    """Raised when fetching or validating a Knowledge Atlas export archive fails."""


def build_export_url(base_url: str, bundle: str | None = None) -> str:
    """Validate and normalize a Knowledge Atlas base or `/export.zip` URL."""
    raw = base_url.strip()
    if not raw:
        raise AtlasFetchError("Atlas URL cannot be empty")

    parsed = urllib.parse.urlsplit(raw)
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.netloc:
        raise AtlasFetchError(
            f"Unsupported URL scheme or host in {base_url!r}; only http and https are allowed."
        )

    path = parsed.path.rstrip("/")
    if not path.endswith("/export.zip"):
        path = f"{path}/export.zip" if path else "/export.zip"

    query = parsed.query
    if bundle is not None and bundle.strip():
        params = urllib.parse.parse_qs(query, keep_blank_values=True)
        params["bundle"] = [bundle.strip()]
        query = urllib.parse.urlencode(params, doseq=True)

    return urllib.parse.urlunsplit((parsed.scheme, parsed.netloc, path, query, ""))


def fetch_atlas_bundle(
    base_url: str,
    *,
    bundle: str | None = None,
    token: str | None = None,
    timeout: float = 30.0,
    max_bytes: int = MAX_ZIP_UNCOMPRESSED_BYTES,
) -> tuple[str, list[BundleEntry]]:
    """Fetch a Knowledge Atlas `/export.zip` bundle and parse its `.md` entries safely."""
    export_url = build_export_url(base_url, bundle=bundle)
    headers = {
        "Accept": "application/zip",
        "User-Agent": f"freshgraph/{__version__}",
    }
    if token is not None and token.strip():
        headers["Authorization"] = f"Bearer {token.strip()}"

    req = urllib.request.Request(export_url, headers=headers, method="GET")
    host = (urllib.parse.urlsplit(export_url).hostname or "").lower()
    opener = (
        urllib.request.build_opener(urllib.request.ProxyHandler({}))
        if host in {"127.0.0.1", "localhost", "::1"}
        else urllib.request.build_opener()
    )
    try:
        with opener.open(req, timeout=timeout) as resp:
            data = resp.read(max_bytes + 1)
    except urllib.error.HTTPError as exc:
        raise AtlasFetchError(
            f"Knowledge Atlas export failed with HTTP {exc.code}: {exc.reason}"
        ) from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise AtlasFetchError(f"Failed to reach Knowledge Atlas at {export_url}: {exc}") from exc

    if len(data) > max_bytes:
        raise AtlasFetchError(f"Knowledge Atlas export exceeds size limit ({max_bytes} bytes)")

    entries = read_zip(data)
    bundle_name = bundle.strip() if bundle and bundle.strip() else "atlas"
    return bundle_name, entries
