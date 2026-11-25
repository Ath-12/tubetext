"""Tests for the command line."""

import pytest

from tubetext import __version__
from tubetext.cli import main


def test_version_prints_number_only(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exit_info:
        main(["--version"])
    assert exit_info.value.code == 0
    assert capsys.readouterr().out == "0.1.0\n"


def test_version_constant() -> None:
    assert __version__ == "0.1.0"


def test_unknown_option_exits_with_bad_input_code() -> None:
    with pytest.raises(SystemExit) as exit_info:
        main(["--no-such-option"])
    assert exit_info.value.code == 2
