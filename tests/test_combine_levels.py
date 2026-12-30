import runpy

import combine_levels
import pytest
from combine_levels import main, parse

CPP = "unit component integration"


@pytest.mark.parametrize(
    ("value", "configured", "levels"),
    [
        ("unit component", CPP, ["unit", "component"]),
        ("  integration   unit ", CPP, ["integration", "unit"]),
        ("unit component integration", CPP, ["unit", "component", "integration"]),
    ],
)
def test_accepts(value, configured, levels):
    assert parse(value, CPP, configured) == levels


@pytest.mark.parametrize(
    ("value", "configured", "message"),
    [
        ("unit", CPP, "at least two"),
        ("   ", CPP, "at least two"),
        ("unit unit", CPP, "more than once"),
        ("unit lint", CPP, "unknown name 'lint'"),
        ("Unit component", CPP, "unknown name 'Unit'"),
        ("unit\ncomponent", CPP, "unknown name 'unit\\ncomponent'"),
        ("unit component\n", CPP, "unknown name 'component\\n'"),
        ("unit component", "unit", "component is empty"),
        ("unit component", "", "unit, component is empty"),
    ],
)
def test_refuses(value, configured, message):
    with pytest.raises(ValueError, match=message.replace("\\", "\\\\")):
        parse(value, CPP, configured)


def test_main(capsys):
    arguments = ["--allowed", "lint unit", "--configured", " lint unit"]
    assert main(["--levels", "lint unit", *arguments]) == 0
    assert "lint, unit" in capsys.readouterr().out
    assert main(["--levels", "lint", *arguments]) == 1
    assert capsys.readouterr().err.startswith("::error::combine-levels ")


def test_script_entry_point(monkeypatch):
    arguments = ["--levels", "unit", "--allowed", "unit", "--configured", "unit"]
    monkeypatch.setattr("sys.argv", ["combine_levels.py", *arguments])
    with pytest.raises(SystemExit) as exit_info:
        runpy.run_path(combine_levels.__file__, run_name="__main__")
    assert exit_info.value.code == 1
