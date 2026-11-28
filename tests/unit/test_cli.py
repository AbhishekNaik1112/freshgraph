"""Unit tests for FreshGraph CLI stub."""

from __future__ import annotations

from typer.testing import CliRunner

from freshgraph import __version__
from freshgraph.cli import app

runner = CliRunner()


def test_cli_version() -> None:
    result = runner.invoke(app, ["--version"])
    assert result.exit_code == 0
    assert f"freshgraph {__version__}" in result.stdout


def test_cli_help_lists_commands() -> None:
    result = runner.invoke(app, ["--help"])
    assert result.exit_code == 0
    assert "check" in result.stdout
    assert "mcp" in result.stdout
