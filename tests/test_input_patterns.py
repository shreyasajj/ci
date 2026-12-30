import runpy

import input_patterns
import pytest
from input_patterns import combine, main


@pytest.mark.parametrize(
    ("lines", "pattern"),
    [
        ("files-unit", "files-unit"),
        ("\n  files-cross-*-integration \n\n", "files-cross-*-integration"),
        ("files-a\nfiles-b.?_1\nfiles-a", "{files-a,files-b.?_1}"),
    ],
)
def test_combine(lines, pattern):
    assert combine(lines) == pattern


@pytest.mark.parametrize("lines", ["", " \n", "a b", "{a,b}", "a,b", "a/b", "!a", "[ab]"])
def test_refuses(lines):
    with pytest.raises(ValueError):
        combine(lines)


def test_main(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("GITHUB_OUTPUT", str(tmp_path / "output"))
    assert main(["--patterns", "a\nb"]) == 0
    assert (tmp_path / "output").read_text() == "pattern={a,b}\n"
    assert main(["--patterns", "a/b"]) == 1
    assert "::error::download-artifacts: 'a/b'" in capsys.readouterr().err


def test_script_entry_point(monkeypatch):
    monkeypatch.setattr("sys.argv", ["input_patterns.py", "--patterns", ""])
    with pytest.raises(SystemExit) as exit_info:
        runpy.run_path(input_patterns.__file__, run_name="__main__")
    assert exit_info.value.code == 1
