"""FreshGraph CLI entry point."""

from __future__ import annotations

import os
from pathlib import Path

import typer

from freshgraph import __version__
from freshgraph.audit import audit_atlas, audit_target, should_fail_gate
from freshgraph.bundle import BundleReadError
from freshgraph.contradictions import LLMCache, OpenAICompatJudge
from freshgraph.mcp_server import MCPNotInstalledError, run_stdio_server
from freshgraph.models import AuditReport
from freshgraph.reporters import (
    render_console,
    render_json,
    render_markdown,
    render_sarif,
)

app = typer.Typer(
    name="freshgraph",
    help="CPU-light, deterministic-first knowledge freshness and contradiction auditor.",
    no_args_is_help=True,
)

_VALID_FORMATS = {"table", "json", "md", "sarif"}


def _version_callback(value: bool) -> None:
    if value:
        typer.echo(f"freshgraph {__version__}")
        raise typer.Exit()


@app.callback()
def main(
    version: bool = typer.Option(
        False,
        "--version",
        "-V",
        help="Show the FreshGraph version and exit.",
        callback=_version_callback,
        is_eager=True,
    ),
) -> None:
    """FreshGraph CLI root."""


def _build_optional_judge() -> tuple[OpenAICompatJudge, LLMCache]:
    base_url = os.environ.get("FRESHGRAPH_LLM_BASE_URL", "").strip()
    model = os.environ.get("FRESHGRAPH_LLM_MODEL", "").strip()
    api_key = os.environ.get("FRESHGRAPH_LLM_API_KEY", "").strip()
    if not base_url or not model:
        raise ValueError(
            "--llm requires FRESHGRAPH_LLM_BASE_URL and FRESHGRAPH_LLM_MODEL environment variables."
        )
    cache = LLMCache()
    judge = OpenAICompatJudge(base_url=base_url, api_key=api_key, model=model, cache=cache)
    return judge, cache


def _run_audit_source(
    *,
    target: str | None,
    atlas_url: str | None,
    atlas_bundle: str | None,
    logs: str | None,
    stale_days: int,
    use_git: bool,
    require_type: bool,
    llm_judge: OpenAICompatJudge | None,
) -> AuditReport:
    if target is not None and atlas_url is not None:
        raise ValueError("Provide either TARGET or --atlas-url, not both.")
    if target is None and atlas_url is None:
        raise ValueError("Provide a TARGET directory/.zip or --atlas-url.")

    if atlas_url is not None:
        token = os.environ.get("FRESHGRAPH_ATLAS_TOKEN")
        return audit_atlas(
            atlas_url,
            bundle=atlas_bundle,
            token=token,
            logs_path=logs,
            stale_days=stale_days,
            require_type=require_type,
            llm_judge=llm_judge,
        )
    assert target is not None
    return audit_target(
        target,
        logs_path=logs,
        stale_days=stale_days,
        use_git=use_git,
        require_type=require_type,
        llm_judge=llm_judge,
    )


@app.command()
def check(
    target: str | None = typer.Argument(
        None, help="Directory path or .zip bundle to audit (omit when using --atlas-url)."
    ),
    atlas_url: str | None = typer.Option(
        None, "--atlas-url", help="Knowledge Atlas base URL to fetch `/export.zip` from."
    ),
    atlas_bundle: str | None = typer.Option(
        None, "--atlas-bundle", help="Optional Knowledge Atlas bundle filter for --atlas-url."
    ),
    logs: str | None = typer.Option(
        None, "--logs", help="Optional JSONL retrieval log path for usage weighting."
    ),
    fmt: str = typer.Option(
        "table", "--format", "-f", help="Output format: table|json|md|sarif."
    ),
    output: str | None = typer.Option(
        None, "--output", "-o", help="Write report output to a file path."
    ),
    fail_on: str = typer.Option(
        "none",
        "--fail-on",
        help="CI gate threshold: none|critical|high|medium|contradiction|<float>.",
    ),
    stale_days: int = typer.Option(180, "--stale-days", min=1, help="Age window in days."),
    require_type: bool = typer.Option(
        False, "--require-type", help="Require OKF `type` frontmatter field."
    ),
    llm: bool = typer.Option(
        False, "--llm", help="Enable optional cached free-tier LLM tie-breaker."
    ),
    no_git: bool = typer.Option(False, "--no-git", help="Disable git log history extraction."),
    quiet: bool = typer.Option(False, "--quiet", "-q", help="Suppress stdout report output."),
) -> None:
    """Audit a Markdown/OKF knowledge base for staleness and contradictions."""
    fmt_norm = fmt.strip().lower()
    if fmt_norm not in _VALID_FORMATS:
        typer.echo(
            f"Error: invalid --format {fmt!r}; expected one of table|json|md|sarif.",
            err=True,
        )
        raise typer.Exit(code=2)

    llm_cache: LLMCache | None = None
    judge: OpenAICompatJudge | None = None
    if llm:
        try:
            judge, llm_cache = _build_optional_judge()
        except ValueError as exc:
            typer.echo(f"Error: {exc}", err=True)
            raise typer.Exit(code=2) from exc

    try:
        report = _run_audit_source(
            target=target,
            atlas_url=atlas_url,
            atlas_bundle=atlas_bundle,
            logs=logs,
            stale_days=stale_days,
            use_git=not no_git,
            require_type=require_type,
            llm_judge=judge,
        )
        failed, gate_reason = should_fail_gate(report, fail_on)
    except (BundleReadError, OSError, ValueError) as exc:
        typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(code=2) from exc
    finally:
        if llm_cache is not None:
            llm_cache.close()

    if fmt_norm == "json":
        rendered = render_json(report)
    elif fmt_norm == "md":
        rendered = render_markdown(report)
    elif fmt_norm == "sarif":
        rendered = render_sarif(report)
    else:
        rendered = render_console(report)

    if output is not None:
        out_path = Path(output)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(rendered, encoding="utf-8")
    elif not quiet:
        typer.echo(rendered, nl=not rendered.endswith("\n"))

    if failed:
        if not quiet:
            typer.echo(f"FreshGraph CI gate failed: {gate_reason}", err=True)
        raise typer.Exit(code=1)

    raise typer.Exit(code=0)


@app.command()
def mcp(
    target: str | None = typer.Argument(
        None, help="Directory path or .zip bundle to serve over stdio."
    ),
    atlas_url: str | None = typer.Option(
        None, "--atlas-url", help="Knowledge Atlas base URL to fetch `/export.zip` from."
    ),
    atlas_bundle: str | None = typer.Option(
        None, "--atlas-bundle", help="Optional Knowledge Atlas bundle filter for --atlas-url."
    ),
    logs: str | None = typer.Option(
        None, "--logs", help="Optional JSONL retrieval log path for usage weighting."
    ),
    stale_days: int = typer.Option(180, "--stale-days", min=1, help="Age window in days."),
    require_type: bool = typer.Option(
        False, "--require-type", help="Require OKF `type` frontmatter field."
    ),
    no_git: bool = typer.Option(False, "--no-git", help="Disable git log history extraction."),
) -> None:
    """Start the FreshGraph stdio MCP server."""
    try:
        report = _run_audit_source(
            target=target,
            atlas_url=atlas_url,
            atlas_bundle=atlas_bundle,
            logs=logs,
            stale_days=stale_days,
            use_git=not no_git,
            require_type=require_type,
            llm_judge=None,
        )
        run_stdio_server(report)
    except MCPNotInstalledError as exc:
        typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(code=2) from exc
    except (BundleReadError, OSError, ValueError) as exc:
        typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(code=2) from exc


if __name__ == "__main__":
    app()
