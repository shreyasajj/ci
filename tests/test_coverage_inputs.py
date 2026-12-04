import json
import runpy
import sys
from pathlib import Path

import pytest
from coverage_inputs import LAYOUT, check_dir, check_file, escape, main

COBERTURA = Path(__file__).parent / "fixtures" / "cobertura"


def write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


ISTANBUL = json.dumps({"/w/src/a.js": {"path": "/w/src/a.js", "statementMap": {}, "s": {}}})
NO_JSON = "ReportGenerator cannot read JSON coverage; use an lcov or cobertura reporter"


@pytest.mark.parametrize(
    ("name", "text"),
    [
        ("1-coverage.xml", "<coverage><packages/></coverage>"),
        ("1-jacoco.xml", '<?xml version="1.0"?><report name="x"/>'),
        ("1-opencover.xml", "<CoverageSession/>"),
        ("1-ns.xml", '<coverage xmlns="urn:x"/>'),
        ("1-lcov.info", "TN:\nSF:/w/src/a.js\nDA:1,1\nend_of_record\n"),
        ("2-lcov", "SF:a.js\nend_of_record\n"),
    ],
)
def test_good_files_pass(tmp_path, name, text):
    assert check_file(write(tmp_path / name, text)) is None


def test_reportgenerator_fixtures_pass():
    for file in COBERTURA.glob("*.xml"):
        if file.name != "empty.xml":
            assert check_file(file) is None, file
    assert check_file(COBERTURA / "empty.xml") == "not well-formed XML"


@pytest.mark.parametrize(
    ("name", "text", "reason"),
    [
        ("1-coverage.xml", "<coverage><packages>", "not well-formed XML"),
        ("1-junit.xml", "<testsuite/>", "unknown coverage format <testsuite>"),
        ("1-coverage-final.json", ISTANBUL, NO_JSON),
        ("1-empty.json", "{}", NO_JSON),
        ("1-x.json", "{not json", NO_JSON),
        ("1-lcov.info", "TN:\nDA:1,1\n", "no SF: record"),
        ("1-lcov.info", "", "no SF: record"),
    ],
)
def test_bad_files_name_the_reason(tmp_path, name, text, reason):
    assert check_file(write(tmp_path / name, text)) == reason


def test_unreadable_files_are_bad(tmp_path):
    (tmp_path / "1-lcov.info").write_bytes(b"\xff\xfe SF:")
    assert check_file(tmp_path / "1-lcov.info").startswith("unreadable")
    assert check_file(tmp_path / "missing.info").startswith("unreadable")
    assert check_file(tmp_path / "missing.xml").startswith("not well-formed XML")


def test_check_dir_marks_the_level_and_combined(tmp_path):
    write(tmp_path / "ci-coverage-unit-a" / "1-coverage.xml", "<coverage/>")
    write(tmp_path / "ci-coverage-unit-b" / "1-lcov.info", "nothing")
    write(tmp_path / "ci-coverage-integration-c" / "1-coverage.xml", "<coverage")
    write(tmp_path / "ci-coverage-component-d" / "1-coverage.xml", "<coverage/>")
    failed, errors = check_dir(tmp_path)
    assert failed == ["unit", "integration", "combined"]
    assert errors == [
        "coverage file 'ci-coverage-integration-c/1-coverage.xml' is not usable: not well-formed XML",
        "coverage file 'ci-coverage-unit-b/1-lcov.info' is not usable: no SF: record",
    ]


def test_check_dir_unexpected_layout_fails_closed(tmp_path):
    write(tmp_path / "stray" / "1-x.xml", "<testsuite/>")
    write(tmp_path / "loose.xml", "<coverage/>")
    (tmp_path / "ci-coverage-unit-a" / "sub").mkdir(parents=True)
    failed, errors = check_dir(tmp_path)
    assert failed == ["unit", "combined"]
    assert errors == [
        "unexpected folder 'ci-coverage-unit-a/sub' in the downloaded coverage: " + LAYOUT,
        "unexpected file 'loose.xml' in the downloaded coverage: " + LAYOUT,
        "unexpected folder 'stray' in the downloaded coverage: " + LAYOUT,
    ]


def test_check_dir_flat_single_artifact_fails(tmp_path):
    # download-artifact puts the files of a lone matching artifact straight into the path.
    write(tmp_path / "1-coverage.xml", "<coverage/>")
    failed, errors = check_dir(tmp_path)
    assert failed == ["combined"]
    assert errors == ["unexpected file '1-coverage.xml' in the downloaded coverage: " + LAYOUT]


def test_check_dir_single_artifact_passes(tmp_path):
    write(tmp_path / "ci-coverage-unit-unit" / "1-coverage.xml", "<coverage/>")
    assert check_dir(tmp_path) == ([], [])


def test_check_dir_clean_or_missing(tmp_path):
    assert check_dir(tmp_path / "missing") == ([], [])
    write(tmp_path / "ci-coverage-unit-a" / "1-coverage.xml", "<coverage/>")
    assert check_dir(tmp_path) == ([], [])


def test_main_writes_output_and_errors(tmp_path, capsys):
    write(tmp_path / "in" / "ci-coverage-unit-a" / "1-coverage.xml", "<coverage")
    out = write(tmp_path / "out", "x=1\n")
    assert main(["--dir", str(tmp_path / "in"), "--output", str(out)]) == 0
    assert out.read_text() == "x=1\nfailed=unit,combined\n"
    assert (
        "::error::coverage file 'ci-coverage-unit-a/1-coverage.xml' is not usable" in capsys.readouterr().err
    )


def test_main_defaults_to_github_output_else_stdout(tmp_path, capsys, monkeypatch):
    out = tmp_path / "out"
    monkeypatch.setenv("GITHUB_OUTPUT", str(out))
    assert main(["--dir", str(tmp_path / "none")]) == 0
    assert out.read_text() == "failed=\n"
    monkeypatch.delenv("GITHUB_OUTPUT")
    assert main(["--dir", str(tmp_path / "none")]) == 0
    assert capsys.readouterr().out == "failed=\n"


def test_runs_as_script(tmp_path, monkeypatch):
    script = Path(__file__).parent.parent / "scripts" / "coverage_inputs.py"
    monkeypatch.setattr(sys, "argv", [str(script), "--dir", str(tmp_path), "--output", str(tmp_path / "o")])
    with pytest.raises(SystemExit) as exc:
        runpy.run_path(str(script), run_name="__main__")
    assert exc.value.code == 0


def test_error_annotations_are_escaped(tmp_path, capsys):
    write(tmp_path / "in" / "ci-coverage-unit-a" / "1-100%.json", "{}")
    assert main(["--dir", str(tmp_path / "in"), "--output", str(tmp_path / "o")]) == 0
    err = capsys.readouterr().err
    assert "::error::coverage file 'ci-coverage-unit-a/1-100%25.json' is not usable" in err


def test_escape():
    assert escape("a%b\rc\nd") == "a%25b%0Dc%0Ad"


def test_check_dir_planned_artifact_missing_fails_its_level(tmp_path):
    write(tmp_path / "ci-coverage-unit-a" / "1-coverage.xml", "<coverage/>")
    failed, errors = check_dir(tmp_path, ["ci-coverage-unit-a", "ci-coverage-integration-b", "ci-coverage-x"])
    assert failed == ["integration", "combined"]
    assert errors == [
        "artifact 'ci-coverage-integration-b' was planned but its folder is missing after the download",
        "artifact 'ci-coverage-x' was planned but its folder is missing after the download",
    ]
    assert check_dir(tmp_path / "missing", ["ci-coverage-unit-a"])[0] == ["unit", "combined"]


def test_main_checks_the_planned_artifacts(tmp_path, capsys):
    write(tmp_path / "in" / "ci-coverage-unit-a" / "1-coverage.xml", "<coverage/>")
    out = tmp_path / "out"
    args = ["--dir", str(tmp_path / "in"), "--output", str(out)]
    assert main([*args, "--artifacts", "\nci-coverage-unit-a\n ci-coverage-unit-b \n"]) == 0
    assert out.read_text() == "failed=unit,combined\n"
    assert "::error::artifact 'ci-coverage-unit-b' was planned" in capsys.readouterr().err
