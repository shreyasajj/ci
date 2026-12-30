import json
import runpy
import shutil
from pathlib import Path

import pytest
from cobertura import FileCoverage
from junit import LevelResult, Row, TestCase
from report import LEVELS, declared_levels, main, normalise, normalise_path, parse_gates, render

FIXTURES = Path(__file__).parent / "fixtures"

TestCase.__test__ = False


def level(name="unit", passed=3, failed=0, skipped=0, note="", cases=(), skips=()):
    return LevelResult(
        name,
        rows=[Row("suite", passed, failed, skipped, 1.5, note)],
        failed=list(cases),
        skipped=list(skips),
    )


def cov(path="src/a.py", covered=10, total=10, **kw):
    return {path: FileCoverage(path, lines_covered=covered, lines_total=total, **kw)}


def run(tests=None, coverage=None, gates=None, needs=None, **kw):
    tests = {"unit": level(), **(tests or {})}
    return render("T", tests, coverage or {}, gates or {}, needs or {}, **kw)


def test_parse_gates():
    assert parse_gates("combined=100\n\n unit = 90.5 \n") == {"combined": 100.0, "unit": 90.5}
    assert parse_gates("") == {}


@pytest.mark.parametrize("text", ["lint=90", "unit", "unit=abc", "unit=101", "unit=-1"])
def test_parse_gates_rejects(text):
    with pytest.raises(ValueError):
        parse_gates(text)


def test_absent_level_shown_as_not_in_repository():
    md, reasons = run()
    assert md.startswith("## T\n")
    assert "| component | ⏭️ not in this repository | – |" in md
    assert "### Component tests" not in md
    assert "### Unit tests" in md
    assert reasons == []


def test_combined_gate_pass_and_fail():
    md, reasons = run(coverage={"combined": cov(covered=10, total=10)}, gates={"combined": 100})
    assert reasons == []
    assert "✅ meets the 100% gate" in md and "**100.0%**" in md
    md, reasons = run(coverage={"combined": cov(covered=199, total=200)}, gates={"combined": 100})
    assert "combined line coverage 99.5% is below the 100% gate" in reasons[0]
    assert "❌ below the 100% gate" in md


def test_gate_message_never_rounds_up_to_the_gate():
    _, reasons = run(coverage={"combined": cov(covered=9999, total=10000)}, gates={"combined": 100})
    assert "99.9% is below" in reasons[0]


def test_no_gate_below_100_marks_standard_without_failing():
    md, reasons = run(coverage={"combined": cov(covered=9, total=10)})
    assert reasons == []
    assert "⚠️ below the 100% standard" in md
    md, _ = run(coverage={"combined": cov()})
    assert "✅ 100%" in md


def test_level_gate():
    coverage = {"unit": cov(covered=8, total=10), "combined": cov()}
    _, reasons = run(coverage=coverage, gates={"unit": 100})
    assert reasons == ["unit line coverage 80.0% is below the 100% gate"]
    _, reasons = run(coverage=coverage, gates={"unit": 80, "combined": 100})
    assert reasons == []


def test_gated_level_without_coverage_data_fails():
    md, reasons = run(gates={"unit": 100})
    assert "unit has no coverage data" in reasons
    assert "| no coverage data |" in md
    _, reasons = run()
    assert reasons == []


def test_empty_coverage_counts_as_no_data():
    _, reasons = run(coverage={"unit": {}, "combined": {}}, gates={"unit": 50, "combined": 50})
    assert reasons == ["unit has no coverage data", "combined has no coverage data"]


def test_combined_without_data_and_no_gate_is_quiet():
    md, reasons = run()
    assert "| Combined | – |" in md and "no coverage data" in md
    assert reasons == []


def test_unreadable_coverage():
    md, reasons = run(coverage={}, unreadable=["unit", "combined"])
    assert md.count("unreadable coverage data") == 2
    assert reasons == ["unit coverage data is unreadable", "combined coverage data is unreadable"]


def test_failed_level_fails_report():
    bad = level(failed=1, cases=[TestCase("suite", "t", "failed", "boom")])
    md, reasons = run(tests={"unit": bad})
    assert reasons == ["unit tests failed"]
    assert "❌ failed" in md


def test_failed_level_marks_its_coverage_incomplete():
    bad = level(failed=1, cases=[TestCase("suite", "t", "failed", "boom")])
    md, reasons = run(tests={"unit": bad}, coverage={"unit": cov(covered=8, total=10)}, gates={"unit": 90})
    assert "| 80.0% (coverage incomplete: level failed) | – | – |" in md
    assert reasons == ["unit tests failed", "unit line coverage 80.0% is below the 90% gate"]
    md, _ = run(tests={"unit": bad})
    assert "| no coverage data (coverage incomplete: level failed) |" in md
    md, _ = run(coverage={"unit": cov(covered=8, total=10)})
    assert "incomplete" not in md


def test_level_failed_by_note_lists_note():
    md, reasons = run(tests={"unit": level(note="no results: x|y")})
    assert reasons == ["unit tests failed"]
    assert "(no results: x\\|y)" in md


def test_failed_need_listed_and_fails():
    md, reasons = run(needs={"lint": "failure", "unit": "success", "x": "skipped"})
    assert reasons == ["job lint: failure"]
    assert "### Jobs" in md and "| lint | ❌ failure |" in md
    assert "| x | ⏭️ skipped |" in md and "| unit | ✅ success |" in md
    _, reasons = run(needs={"lint": "cancelled"})
    assert reasons == ["job lint: cancelled"]
    md, reasons = run(needs={"a": "success", "b": "skipped"})
    assert "### Jobs" not in md and reasons == []


def test_failure_lists_capped_at_50():
    cases = [TestCase("suite", f"t{i}", "failed", "m") for i in range(60)]
    skips = [TestCase("suite", f"s{i}", "skipped", "") for i in range(51)]
    md, _ = run(tests={"unit": level(failed=60, cases=cases, skips=skips)})
    failed, skipped = md.split("#### Failed")[1].split("#### Skipped")
    assert failed.count("- **suite**") == 50 and "and 10 more not shown" in failed
    assert skipped.count("- **suite**") == 50 and "and 1 more not shown" in skipped
    assert "`t0`: m" in failed and "`s0`\n" in skipped


def test_long_message_truncated():
    case = TestCase("suite", "t", "failed", "word " * 200)
    md, _ = run(tests={"unit": level(failed=1, cases=[case])})
    assert "…" in md and len(max(md.splitlines(), key=len)) < 450


def test_markdown_injection_in_names_escaped():
    case = TestCase("r|w", "a|b</summary>`x`", "failed", "<b>")
    md, _ = run(tests={"unit": level(failed=1, cases=[case])})
    assert "a\\|b&lt;/summary&gt;'x'" in md
    assert "**r\\|w**" in md and ": &lt;b&gt;" in md
    assert "</summary>" not in md.replace("<summary>Lines covered per file</summary>", "")


def test_per_file_table_sorted_merged_and_capped():
    coverage = {
        "unit": {**cov("b.py", 1, 2), **cov("a.py", 2, 2)},
        "combined": cov("b.py", 2, 2),
    }
    md, _ = run(coverage=coverage)
    table = md.split("Lines covered per file</summary>")[1]
    assert table.index("| a.py | 100.0% | – | – | – |") < table.index("| b.py | 50.0% | – | – | 100.0% |")
    big = {"combined": {f"f{i:04}.py": FileCoverage(f"f{i:04}.py", 1, 1) for i in range(503)}}
    md, _ = run(coverage=big)
    assert md.count("| f0") == 500 and "and 3 more files not shown" in md
    assert "<details>" not in run()[0]


def test_normalise_path():
    assert normalise_path("/ws/src/a.py", "/ws") == "src/a.py"
    assert normalise_path("/ws/src/a.py", "/ws/") == "src/a.py"
    assert normalise_path("C:\\x\\a.py", "/ws") == "C:/x/a.py"
    assert normalise_path("/other/a.py", "/ws") == "/other/a.py"
    assert normalise_path("/wsx/a.py", "/ws") == "/wsx/a.py"


def test_normalise_merges_collisions():
    files = {**cov("/ws/a.py", 1, 2), **cov("a.py", 1, 2)}
    merged = normalise(files, "/ws")
    assert list(merged) == ["a.py"] and merged["a.py"].lines_total == 4


def write_cobertura(path, filename, hits=1):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        f'<coverage><packages><package><classes><class filename="{filename}"><lines>'
        f'<line number="1" hits="{hits}"/></lines></class></classes></package></packages></coverage>'
    )


def test_cli_same_file_absolute_and_relative_is_one_row(tmp_path, capsys):
    write_cobertura(tmp_path / "cov" / "unit" / "Cobertura.xml", "/ws/src/a.py")
    write_cobertura(tmp_path / "cov" / "combined" / "Cobertura.xml", "src/a.py")
    (tmp_path / "res").mkdir()
    code = main(
        [
            "--title",
            "T",
            "--results",
            str(tmp_path / "res"),
            "--coverage",
            str(tmp_path / "cov"),
            "--root",
            "/ws",
        ]
    )
    out = capsys.readouterr().out
    assert code == 0
    assert out.count("| src/a.py |") == 1 and "/ws/src" not in out


def test_cli_root_defaults(tmp_path, capsys, monkeypatch):
    write_cobertura(tmp_path / "cov" / "combined" / "Cobertura.xml", str(tmp_path / "a.py"))
    (tmp_path / "res").mkdir()
    monkeypatch.setenv("GITHUB_WORKSPACE", str(tmp_path))
    args = ["--title", "T", "--results", str(tmp_path / "res"), "--coverage", str(tmp_path / "cov")]
    main(args)
    assert "| a.py |" in capsys.readouterr().out
    monkeypatch.delenv("GITHUB_WORKSPACE")
    monkeypatch.chdir(tmp_path)
    main(args)
    assert "| a.py |" in capsys.readouterr().out


def make_artifact(root, name, source):
    target = root / name
    target.mkdir(parents=True)
    shutil.copy(FIXTURES / "junit" / source, target / "junit.xml")
    (target / "outcome.json").write_text(json.dumps({"outcome": "failure", "id": "pytest"}))


def test_cli_end_to_end(tmp_path, capsys):
    res, covdir = tmp_path / "res", tmp_path / "cov"
    make_artifact(res, "ci-tests-unit-1", "pytest/junit.xml")
    make_artifact(res, "ci-tests-integration-2", "jest/junit.xml")
    (res / "ci-tests-integration-2" / "outcome.json").write_text(json.dumps({"outcome": "failure"}))
    (res / "stray").mkdir()
    (res / "ci-tests-unit-file").write_text("not a dir")
    (covdir / "combined").mkdir(parents=True)
    shutil.copy(
        FIXTURES / "cobertura" / "reportgenerator_coveragepy.xml", covdir / "combined" / "Cobertura.xml"
    )
    (covdir / "unit").mkdir()
    (covdir / "unit" / "Cobertura.xml").write_text("<coverage")
    needs = json.dumps(
        {"lint": {"result": "failure", "outputs": {}}, "unit": {"result": "success"}, "n": "skipped"}
    )
    code = main(
        [
            "--title",
            "Tests",
            "--results",
            str(res),
            "--coverage",
            str(covdir),
            "--gates",
            "combined=100",
            "--needs",
            needs,
            "--root",
            str(tmp_path),
        ]
    )
    out, err = capsys.readouterr()
    assert code == 1
    assert out.startswith("## Tests\n")
    for fragment in (
        "### Jobs",
        "### Unit tests",
        "### Integration tests",
        "unreadable coverage data",
        "❌ below the 100% gate",
        "| component | ⏭️ not in this repository",
    ):
        assert fragment in out
    assert "::error::job lint: failure" in err
    assert "::error::unit coverage data is unreadable" in err
    assert "::error::unexpected folder 'stray' in the downloaded test results" in err
    assert "::error::unexpected file 'ci-tests-unit-file' in the downloaded test results" in err
    assert "### Problems" in out


def test_cli_passing_run(tmp_path, capsys):
    (tmp_path / "res").mkdir()
    (tmp_path / "nocov").mkdir()
    assert (
        main(["--title", "T", "--results", str(tmp_path / "res"), "--coverage", str(tmp_path / "nocov")]) == 0
    )
    assert capsys.readouterr().err == ""
    assert main(["--title", "T", "--results", str(tmp_path / "missing"), "--coverage", str(tmp_path)]) == 0


@pytest.mark.parametrize("extra", [["--gates", "bogus=1"], ["--needs", "[1]"], ["--needs", "{oops"]])
def test_cli_rejects_bad_input(tmp_path, extra):
    with pytest.raises(SystemExit) as exc:
        main(["--title", "T", "--results", str(tmp_path), "--coverage", str(tmp_path), *extra])
    assert exc.value.code == 2


def test_cli_needs_plain_string_values(tmp_path, capsys):
    code = main(
        [
            "--title",
            "T",
            "--results",
            str(tmp_path),
            "--coverage",
            str(tmp_path),
            "--needs",
            '{"a": "failure", "b": {}}',
        ]
    )
    assert code == 1 and "| b | ❌ unknown |" in capsys.readouterr().out


def test_unknown_need_results_fail_closed():
    md, reasons = run(needs={"a": "unknown", "b": "None", "c": "weird"})
    assert reasons == ["job a: unknown", "job b: None", "job c: weird"]
    assert "| c | ❌ weird |" in md


def test_gate_on_absent_level_fails():
    _, reasons = run(gates={"component": 90})
    assert reasons == ["component gate is set but there are no component test results"]


def test_unreadable_coverage_for_absent_level_reported():
    md, reasons = run(unreadable=["component"])
    assert reasons == ["component coverage data is unreadable"]
    assert "| component | ⏭️ not in this repository | – | – | – | unreadable coverage data |" in md


def test_level_rows_capped():
    rows = [Row(f"r{i:04}", 1, 0, 0, None) for i in range(503)]
    md, _ = run(tests={"unit": LevelResult("unit", rows=rows)})
    assert md.count("| r0") == 500 and "and 3 more rows not shown" in md


def test_leading_dot_slash_normalised():
    assert normalise_path("./src/a.py", "/ws") == "src/a.py"
    assert list(normalise({**cov("./a.py"), **cov("a.py")}, "/ws")) == ["a.py"]


def test_levels_constant():
    assert LEVELS == ("unit", "component", "integration")


def test_runs_as_script(tmp_path):
    with pytest.raises(SystemExit) as exc:
        runpy.run_path(
            str(Path(__file__).parent.parent / "scripts" / "report.py"),
            run_name="__main__",
            init_globals={},
        )
    assert exc.value.code == 2


def test_merge_failed_coverage_fails_closed():
    md, reasons = run(
        tests={"integration": level("integration")},
        coverage={"unit": cov(), "combined": cov()},
        merge_failed=["unit", "integration", "combined"],
    )
    assert md.count("⚠️ coverage merge failed or input unusable") == 3
    assert "**100.0%**" not in md
    assert reasons == [
        "coverage merge failed for unit",
        "coverage merge failed for integration",
        "coverage merge failed for combined",
    ]


def test_merge_failed_for_absent_level_reported():
    md, reasons = run(merge_failed=["component"])
    assert reasons == ["coverage merge failed for component"]
    assert (
        "| component | ⏭️ not in this repository | – | – | – | ⚠️ coverage merge failed or input unusable |"
        in md
    )


def test_merge_failed_wins_over_unreadable():
    _, reasons = run(unreadable=["combined"], merge_failed=["combined"])
    assert reasons == ["coverage merge failed for combined"]


def test_cli_coverage_failed(tmp_path, capsys):
    args = ["--title", "T", "--results", str(tmp_path), "--coverage", str(tmp_path)]
    assert main([*args, "--coverage-failed", " unit, ,combined "]) == 1
    captured = capsys.readouterr()
    assert "⚠️ coverage merge failed or input unusable" in captured.out
    assert "::error::coverage merge failed for unit" in captured.err
    assert "::error::coverage merge failed for combined" in captured.err
    assert main([*args, "--coverage-failed", ""]) == 0


def test_cli_rejects_unknown_coverage_failed(tmp_path):
    with pytest.raises(SystemExit) as exc:
        main(
            [
                "--title",
                "T",
                "--results",
                str(tmp_path),
                "--coverage",
                str(tmp_path),
                "--coverage-failed",
                "lint",
            ]
        )
    assert exc.value.code == 2


def test_cli_test_rows_are_relative_and_carry_their_id(tmp_path, capsys):
    res = tmp_path / "res"
    for name in ("a", "b"):
        target = res / f"ci-tests-unit-{name}"
        target.mkdir(parents=True)
        (target / "junit.xml").write_text(
            f'<testsuites><testcase file="/ws/{name}/tests/x.test.js" name="t">'
            '<failure message="boom"/></testcase></testsuites>'
        )
        meta = {"id": name, "outcome": "failure"}
        if name == "a":
            meta["working-directory"] = "/ws/a"
        (target / "outcome.json").write_text(json.dumps(meta))
    args = ["--title", "T", "--results", str(res), "--coverage", str(tmp_path / "cov"), "--root", "/ws"]
    assert main(args) == 1
    out = capsys.readouterr().out
    assert "| a: tests/x.test.js | 0 | 1 |" in out
    assert "| b: b/tests/x.test.js | 0 | 1 |" in out
    assert "- **a: tests/x.test.js** `t`: boom" in out
    assert "/ws/" not in out


def run_cli(res, covdir, *extra):
    return main(["--title", "T", "--results", str(res), "--coverage", str(covdir), "--root", "/ws", *extra])


def test_cli_flat_layout_fails_closed(tmp_path, capsys):
    # download-artifact puts the files of a lone matching artifact straight into the path.
    res = tmp_path / "res"
    make_artifact(tmp_path, "res", "pytest/junit.xml")
    assert run_cli(res, tmp_path / "cov") == 1
    out, err = capsys.readouterr()
    assert "::error::unexpected file 'junit.xml' in the downloaded test results" in err
    assert "::error::unexpected file 'outcome.json' in the downloaded test results" in err
    assert "- unexpected file 'junit.xml' in the downloaded test results" in out


def test_cli_single_artifact_is_reported(tmp_path, capsys):
    res = tmp_path / "res"
    artifact = res / "ci-tests-unit-unit"
    artifact.mkdir(parents=True)
    (artifact / "junit.xml").write_text(
        '<testsuites><testsuite name="s"><testcase classname="t" name="a" file="tests/t.py"/>'
        '<testcase classname="t" name="b" file="tests/t.py"/></testsuite></testsuites>'
    )
    (artifact / "outcome.json").write_text(json.dumps({"outcome": "success", "id": "unit"}))
    write_cobertura(tmp_path / "cov" / "unit" / "Cobertura.xml", "/ws/src/a.py")
    write_cobertura(tmp_path / "cov" / "combined" / "Cobertura.xml", "/ws/src/a.py")
    needs = json.dumps({"ci": {"result": "success", "outputs": {"test-levels": "unit,,"}}})
    code = run_cli(res, tmp_path / "cov", "--needs", needs)
    out, err = capsys.readouterr()
    assert "| unit | ✅ passed | 2 | 0 | 0 | 100.0% |" in out
    assert "| component | ⏭️ not in this repository |" in out
    assert "| Combined | ✅ 100% |" in out
    assert "### Problems" not in out
    assert (code, err) == (0, "")


def test_problems_section_capped():
    md, reasons = run(problems=[f"p{i}" for i in range(55)])
    assert reasons[-1] == "p54" and len(reasons) == 55
    assert md.count("\n- p") == 50 and "… and 5 more not shown" in md


def test_declared_level_without_results_fails():
    md, reasons = run(tests={"unit": None}, expected={"unit": ["ci", "own"]})
    assert reasons == ["job ci, own ran unit tests, but the report found no unit test results"]
    assert "| unit | ❌ no test results | – |" in md
    md, reasons = run(expected={"unit": ["ci"]})
    assert reasons == [] and "| unit | ✅ passed |" in md


@pytest.mark.parametrize(
    ("needs", "expected", "problems"),
    [
        (
            {"ci": {"result": "success", "outputs": {"test-levels": " unit, ,integration"}}},
            {"unit": ["ci"], "integration": ["ci"]},
            [],
        ),
        (
            {
                "a": {"result": "success", "outputs": {"test-levels": "unit"}},
                "b": {"result": "success", "outputs": {"test-levels": "unit"}},
            },
            {"unit": ["a", "b"]},
            [],
        ),
        ({"ci": {"result": "failure", "outputs": {"test-levels": "unit"}}}, {}, []),
        ({"ci": {"result": "success", "outputs": {}}}, {}, []),
        ({"ci": {"result": "success"}}, {}, []),
        ({"ci": {"result": "success", "outputs": "x"}}, {}, []),
        ({"ci": {"result": "success", "outputs": {"test-levels": 3}}}, {}, []),
        ({"ci": "success"}, {}, []),
        (
            {"ci": {"result": "success", "outputs": {"test-levels": "unit,e2e"}}},
            {"unit": ["ci"]},
            ["job ci declares an unknown test level 'e2e'"],
        ),
    ],
)
def test_declared_levels(needs, expected, problems):
    assert declared_levels(needs) == (expected, problems)


def test_cli_declared_level_without_artifacts_fails(tmp_path, capsys):
    (tmp_path / "res").mkdir()
    needs = json.dumps({"ci": {"result": "success", "outputs": {"test-levels": "unit,,"}}})
    assert run_cli(tmp_path / "res", tmp_path / "cov", "--needs", needs) == 1
    out, err = capsys.readouterr()
    assert "| unit | ❌ no test results |" in out
    assert "::error::job ci ran unit tests, but the report found no unit test results" in err
    needs = json.dumps({"ci": {"result": "success", "outputs": {"test-levels": "unit,bogus"}}})
    assert run_cli(tmp_path / "res", tmp_path / "cov", "--needs", needs) == 1
    assert "::error::job ci declares an unknown test level 'bogus'" in capsys.readouterr().err


def test_cli_planned_artifact_missing_fails(tmp_path, capsys):
    res = tmp_path / "res"
    make_artifact(res, "ci-tests-unit-a", "pytest/junit.xml")
    planned = "ci-tests-unit-a\n\n ci-tests-unit-b \n"
    assert run_cli(res, tmp_path / "cov", "--artifacts", planned) == 1
    out, err = capsys.readouterr()
    message = "artifact 'ci-tests-unit-b' was planned but its folder is missing after the download"
    assert f"::error::{message}" in err
    assert f"- {message}" in out
    assert "'ci-tests-unit-a'" not in err


def passing_unit_artifact(res):
    (res / "ci-tests-unit-a").mkdir(parents=True)
    (res / "ci-tests-unit-a" / "junit.xml").write_text('<testsuite name="s"><testcase name="t"/></testsuite>')
    (res / "ci-tests-unit-a" / "outcome.json").write_text(json.dumps({"outcome": "success", "id": "a"}))


@pytest.mark.parametrize("result", ["failure", "cancelled"])
def test_cli_failed_need_alone_fails_the_report(tmp_path, capsys, result):
    res = tmp_path / "res"
    passing_unit_artifact(res)
    needs = {"ci": {"result": "success", "outputs": {"test-levels": "unit"}}}
    assert run_cli(res, tmp_path / "cov", "--needs", json.dumps(needs)) == 0
    needs["lint"] = {"result": result, "outputs": {}}
    assert run_cli(res, tmp_path / "cov", "--needs", json.dumps(needs)) == 1
    assert capsys.readouterr().err == f"::error::job lint: {result}\n"


def test_cli_strict_results(tmp_path, capsys):
    # The command of ci-tests-unit-b succeeded but wrote no JUnit file: only strict sees it.
    res = tmp_path / "res"
    passing_unit_artifact(res)
    (res / "ci-tests-unit-b").mkdir()
    (res / "ci-tests-unit-b" / "outcome.json").write_text(json.dumps({"outcome": "success", "id": "b"}))
    assert run_cli(res, tmp_path / "cov") == 0
    assert run_cli(res, tmp_path / "cov", "--strict-results", "false") == 0
    assert run_cli(res, tmp_path / "cov", "--strict-results", "true") == 1
    out, err = capsys.readouterr()
    assert "no results: the command succeeded but reported no test" in out
    assert "::error::unit tests failed" in err


SKIPPED_PLATFORM = json.dumps({"ci": {"result": "success"}, "platforms": {"result": "skipped"}})


def empty_artifact(res, name, junit=None):
    (res / name).mkdir(parents=True)
    (res / name / "outcome.json").write_text(json.dumps({"outcome": "success", "id": name}))
    if junit is not None:
        (res / name / "junit.xml").write_text(junit)


def test_cli_required_results_present(tmp_path, capsys):
    res = tmp_path / "res"
    passing_unit_artifact(res)
    required = "\n  ci-tests-unit-a \n\nci-tests-unit-a\n"
    assert run_cli(res, tmp_path / "cov", "--required", required) == 0
    with_input = capsys.readouterr()
    assert run_cli(res, tmp_path / "cov", "--required", "") == 0
    assert run_cli(res, tmp_path / "cov") == 0
    assert capsys.readouterr().out == with_input.out * 2


def test_cli_required_results_missing_though_its_job_was_skipped(tmp_path, capsys):
    res = tmp_path / "res"
    passing_unit_artifact(res)
    arguments = ("--needs", SKIPPED_PLATFORM)
    assert run_cli(res, tmp_path / "cov", *arguments) == 0
    capsys.readouterr()
    required = "ci-tests-unit-a\nci-tests-integration-platform-x\nci-tests-unit-b"
    assert run_cli(res, tmp_path / "cov", *arguments, "--required", required) == 1
    out, err = capsys.readouterr()
    for name in ("ci-tests-integration-platform-x", "ci-tests-unit-b"):
        message = f"the required test results '{name}' are not in this run"
        assert f"::error::{message}" in err and f"- {message}" in out
    assert "'ci-tests-unit-a'" not in err


@pytest.mark.parametrize("junit", [None, '<testsuite name="s"/>', "<testsuite"])
def test_cli_required_results_without_a_test_case(tmp_path, capsys, junit):
    res = tmp_path / "res"
    passing_unit_artifact(res)
    empty_artifact(res, "ci-tests-unit-b", junit)
    assert run_cli(res, tmp_path / "cov", "--required", "ci-tests-unit-b") == 1
    message = "::error::the required test results 'ci-tests-unit-b' hold no test case"
    assert message in capsys.readouterr().err


def test_cli_required_results_one_file_with_a_test_is_enough(tmp_path):
    res = tmp_path / "res"
    empty_artifact(res, "ci-tests-unit-b", '<testsuite name="s"/>')
    (res / "ci-tests-unit-b/more.xml").write_text('<testsuite name="s"><testcase name="t"/></testsuite>')
    assert run_cli(res, tmp_path / "cov", "--required", "ci-tests-unit-b") == 0


@pytest.mark.parametrize("name", ["ci-tests-e2e-a", "files-unit", "ci-tests-unit-", "ci-tests-unit-../a"])
def test_cli_required_results_must_name_test_artifacts(tmp_path, capsys, name):
    passing_unit_artifact(tmp_path / "res")
    assert run_cli(tmp_path / "res", tmp_path / "cov", "--required", name) == 1
    error = f"::error::required-results: {name!r} is not a name like ci-tests-<level>-<id>"
    assert error in capsys.readouterr().err
