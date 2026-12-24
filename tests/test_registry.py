"""The entry for the MCP Registry (server.json) must fit the package and start the server."""

import json
import re
import subprocess
import sys
import tomllib
from pathlib import Path
from typing import Any

import pytest

from tubetext import __version__, cli, commands, gui, mcp_server

ROOT = Path(__file__).resolve().parents[1]
ENTRY: dict[str, Any] = json.loads((ROOT / "server.json").read_text("utf-8"))
(PACKAGE,) = ENTRY["packages"]


def command_line() -> list[str]:
    """Return the arguments of ``uvx``, put together as VS Code does it."""
    line = []
    for argument in PACKAGE["runtimeArguments"]:
        line += [argument["name"], argument["value"]]
    line.append(f"{PACKAGE['identifier']}@{PACKAGE['version']}")
    return line + [argument["value"] for argument in PACKAGE["packageArguments"]]


def test_the_entry_belongs_to_this_version() -> None:
    assert ENTRY["version"] == PACKAGE["version"] == __version__
    assert command_line() == [
        "--with",
        f"tubetext[mcp]=={__version__}",
        f"tubetext@{__version__}",
        "mcp",
    ]


def test_the_entry_keeps_the_rules_of_the_registry() -> None:
    assert 1 <= len(ENTRY["description"]) <= 100
    # With an address here, VS Code would tell uvx to use it as the index, which it is not.
    assert "registryBaseUrl" not in PACKAGE
    assert PACKAGE["transport"] == {"type": "stdio"}
    # PyPI shows the README. The registry looks there for the name, followed by a boundary.
    readme = (ROOT / "README.md").read_text("utf-8")
    assert re.findall(r"mcp-name: (\S+)(?=\s)", readme) == [ENTRY["name"]]


def test_the_guide_shows_the_same_command() -> None:
    _with, extra, *rest = command_line()
    guide = (ROOT / "docs" / "MCP.md").read_text("utf-8")
    assert f'uvx --with "{extra}" {" ".join(rest)}\n' in guide


def test_the_server_needs_no_window_library() -> None:
    """Some Pythons on Linux and macOS come without tkinter."""
    code = (
        "import sys; sys.modules['tkinter'] = None; from tubetext import cli, mcp_server; "
        "mcp_server.main = lambda: 5; sys.exit(cli.main(['mcp']))"
    )
    assert subprocess.run([sys.executable, "-c", code], check=False).returncode == 5  # noqa: S603


def test_the_package_has_what_the_entry_names() -> None:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text("utf-8"))["project"]
    assert project["name"] == PACKAGE["identifier"]
    assert project["scripts"]["tubetext"] == "tubetext.cli:main"
    assert "mcp" in project["optional-dependencies"]
    # The tests are in the source package, so what they read must be there too.
    build = tomllib.loads((ROOT / "pyproject.toml").read_text("utf-8"))["tool"]["hatch"]["build"]
    assert "/server.json" in build["targets"]["sdist"]["include"]


def test_the_command_starts_the_server_and_not_the_window(monkeypatch: pytest.MonkeyPatch) -> None:
    started: list[str] = []
    monkeypatch.setattr(mcp_server, "main", lambda: started.append("server") or 3)
    monkeypatch.setattr(gui, "main", lambda: started.append("window") or 0)
    assert cli.main(command_line()[3:]) == 3
    monkeypatch.setattr(sys, "argv", ["tubetext", "mcp"])
    assert cli.main() == 3
    assert started == ["server", "server"]
    assert cli.SERVER not in commands.COMMANDS


def test_without_the_optional_part_the_command_says_so(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """For programs that leave out the runtime arguments: a message, and no window."""
    monkeypatch.setitem(sys.modules, "mcp.server", None)
    monkeypatch.setattr(gui, "main", lambda: pytest.fail("the window opened"))
    assert cli.main(["mcp"]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "tubetext[mcp]" in captured.err
