import runpy
import sys
from pathlib import Path

import pytest
from env_lines import main, parse_env_lines


def test_parse_valid_lines():
    assert parse_env_lines("\n  # comment\nFOO=bar\n  _A9=x=y \nEMPTY=\n") == [
        "FOO=bar",
        "_A9=x=y ",
        "EMPTY=",
    ]


@pytest.mark.parametrize("line", ["NOEQUALS", "9LEAD=1", "BAD-KEY=1", "=value", "A B=1"])
def test_parse_rejects_bad_lines(line):
    with pytest.raises(ValueError) as exc:
        parse_env_lines(f"OK=1\n{line}")
    assert "line 2" in str(exc.value)


def test_error_never_shows_the_value():
    with pytest.raises(ValueError) as exc:
        parse_env_lines("BAD KEY=secret")
    assert "secret" not in str(exc.value)


def test_main_appends_to_env_file(tmp_path):
    target = tmp_path / "env"
    target.write_text("PREV=1\n")
    assert main(["--lines", "A=1\n\nB=two words", "--file", str(target)]) == 0
    assert target.read_text() == "PREV=1\nA=1\nB=two words\n"


def test_main_writes_nothing_on_error(tmp_path, capsys):
    target = tmp_path / "env"
    assert main(["--lines", "A=1\nbad line", "--file", str(target)]) == 1
    assert not target.exists()
    assert capsys.readouterr().err.startswith("::error::env line 2")


def test_main_uses_github_env_by_default(tmp_path, monkeypatch):
    target = tmp_path / "github_env"
    monkeypatch.setenv("GITHUB_ENV", str(target))
    assert main(["--lines", "X=y"]) == 0
    assert target.read_text() == "X=y\n"


def test_main_needs_a_file(monkeypatch, capsys):
    monkeypatch.delenv("GITHUB_ENV", raising=False)
    assert main(["--lines", "X=y"]) == 2
    assert "::error::" in capsys.readouterr().err


def test_runs_as_script(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "argv", ["env_lines.py", "--lines", "", "--file", str(tmp_path / "e")])
    with pytest.raises(SystemExit) as exc:
        runpy.run_path(str(Path(__file__).parent.parent / "scripts" / "env_lines.py"), run_name="__main__")
    assert exc.value.code == 0
