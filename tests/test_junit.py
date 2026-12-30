import json
from pathlib import Path

import pytest
from junit import (
    ALL_SKIPPED,
    COMMAND_FAILED,
    NO_RESULTS_FAILED,
    NO_RESULTS_PASSED,
    JunitError,
    LevelResult,
    Row,
    TestCase,
    load_level,
    parse_junit,
    relative,
)

FIXTURES = Path(__file__).parent / "fixtures" / "junit"

# TestCase is a data class, not a test class.
TestCase.__test__ = False

TOOLS = {
    "pytest": "pytest/junit.xml",
    "vitest": "vitest/junit.xml",
    "jest": "jest/junit.xml",
    "gradle": "gradle/TEST-SampleTest.xml",
    "ctest": "ctest/junit.xml",
}


def counts(cases):
    return {o: sum(1 for c in cases if c.outcome == o) for o in ("passed", "failed", "skipped")}


@pytest.mark.parametrize("tool", sorted(TOOLS))
def test_parse_tool_counts(tool):
    cases = parse_junit(FIXTURES / TOOLS[tool])
    assert counts(cases) == {"passed": 1, "failed": 1, "skipped": 1}
    failed = next(c for c in cases if c.outcome == "failed")
    if tool == "ctest":
        # ctest keeps the program output in <system-out>; it is appended to the message.
        assert failed.message.startswith("Failed")
        assert "a|b" in failed.message
        assert "second line" in failed.message
    else:
        assert "a|b" in failed.message
        assert "second line" in failed.message


def test_failure_message_keeps_newline_in_attribute():
    cases = parse_junit(FIXTURES / TOOLS["pytest"])
    failed = next(c for c in cases if c.outcome == "failed")
    assert "\n" in failed.message


def write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def test_row_key_prefers_file_then_classname_then_suite(tmp_path):
    xml = """<testsuites><testsuite name="Suite">
      <testcase file="a.py" classname="C" name="t1"/>
      <testcase classname="C" name="t2"/>
      <testcase name="t3"/>
    </testsuite></testsuites>"""
    cases = parse_junit(write(tmp_path / "r.xml", xml))
    assert [c.row for c in cases] == ["a.py", "C", "Suite"]


def test_error_counts_as_failed_and_text_is_the_message(tmp_path):
    xml = (
        """<testsuite name="S"><testcase classname="C" name="t"><error>boom</error></testcase></testsuite>"""
    )
    (case,) = parse_junit(write(tmp_path / "r.xml", xml))
    assert (case.outcome, case.message) == ("failed", "boom")


def test_qt_init_and_cleanup_not_counted_when_passing(tmp_path):
    xml = """<testsuite name="tst_x">
      <testcase classname="tst_x" name="initTestCase"/>
      <testcase classname="tst_x" name="works"/>
      <testcase classname="tst_x" name="cleanupTestCase"/>
    </testsuite>"""
    cases = parse_junit(write(tmp_path / "r.xml", xml))
    assert [c.name for c in cases] == ["works"]


def test_qt_init_counts_when_failing_or_skipped(tmp_path):
    xml = """<testsuite name="tst_x">
      <testcase classname="tst_x" name="initTestCase"><failure message="no display"/></testcase>
      <testcase classname="tst_x" name="cleanupTestCase"><skipped/></testcase>
    </testsuite>"""
    cases = parse_junit(write(tmp_path / "r.xml", xml))
    assert [(c.name, c.outcome) for c in cases] == [
        ("initTestCase", "failed"),
        ("cleanupTestCase", "skipped"),
    ]


def test_malformed_xml_raises():
    with pytest.raises(JunitError):
        parse_junit(FIXTURES / "malformed" / "truncated.xml")


def artifact(root: Path, name: str, level: str, outcome: str, expected=(), files=None) -> Path:
    d = root / name
    d.mkdir(parents=True)
    meta = {"level": level, "id": name, "outcome": outcome, "expected": list(expected)}
    (d / "outcome.json").write_text(json.dumps(meta), encoding="utf-8")
    for rel, text in (files or {}).items():
        write(d / rel, text)
    return d


def fixture_text(key: str) -> str:
    return (FIXTURES / TOOLS[key]).read_text(encoding="utf-8")


def test_load_level_counts_and_failed_lists(tmp_path):
    d = artifact(tmp_path, "unit", "unit", "failure", files={"deep/er/junit.xml": fixture_text("pytest")})
    result = load_level("unit", [d])
    assert isinstance(result, LevelResult)
    assert result.rows == [Row("test_sample", 1, 1, 1, pytest.approx(0.024))]
    assert (result.passed_total, result.failed_total, result.skipped_total) == (1, 1, 1)
    assert [c.name for c in result.failed] == ["test_bad"]
    assert [c.name for c in result.skipped] == ["test_skipped"]
    assert result.ok is False


def test_load_level_ok_when_all_pass(tmp_path):
    xml = '<testsuite name="S"><testcase classname="C" name="t" time="0.5"/></testsuite>'
    d = artifact(tmp_path, "unit", "unit", "success", files={"r.xml": xml})
    result = load_level("unit", [d])
    assert result.ok is True
    assert result.rows[0].time == 0.5


def test_malformed_file_is_a_crashed_row(tmp_path):
    truncated = (FIXTURES / "malformed" / "truncated.xml").read_text(encoding="utf-8")
    d = artifact(tmp_path, "unit", "unit", "failure", files={"truncated.xml": truncated})
    result = load_level("unit", [d])
    (row,) = result.rows
    assert row.key == "truncated"
    assert row.note.startswith("crashed (")
    assert row.failed == 1
    assert result.failed_total == 1
    assert result.ok is False


def test_failed_command_without_results_is_a_row(tmp_path):
    d = artifact(tmp_path, "lint-job", "unit", "failure")
    result = load_level("unit", [d])
    (row,) = result.rows
    assert row.key == "lint-job"
    assert row.note == "no results: the command failed before writing any"
    assert result.ok is False


def test_expected_program_missing(tmp_path):
    xml = '<testsuite name="a"><testcase classname="a" name="t"/></testsuite>'
    d = artifact(tmp_path, "unit", "unit", "success", expected=["a", "b"], files={"r.xml": xml})
    result = load_level("unit", [d])
    by_key = {r.key: r for r in result.rows}
    assert by_key["a"].note == ""
    assert by_key["b"].note == "no results"
    assert by_key["b"].time is None
    assert result.ok is False


def test_rows_summed_across_files_of_one_artifact(tmp_path):
    one = '<testsuite name="s"><testcase classname="k" name="a" time="1"/></testsuite>'
    two = (
        '<testsuite name="s"><testcase classname="k" name="b" time="2"/>'
        '<testcase classname="k" name="c"><skipped/></testcase></testsuite>'
    )
    d = artifact(tmp_path, "one", "unit", "success", files={"r1.xml": one, "r2.xml": two})
    result = load_level("unit", [d])
    (row,) = result.rows
    assert (row.key, row.passed, row.failed, row.skipped, row.time) == ("k", 2, 0, 1, 3.0)
    assert result.ok is True


def test_rows_of_different_artifacts_never_merge_and_carry_the_id(tmp_path):
    one = '<testsuite name="s"><testcase file="tests/a.test.js" name="a" time="1"/></testsuite>'
    two = (
        '<testsuite name="s"><testcase file="tests/a.test.js" name="b" time="2"/>'
        '<testcase file="tests/a.test.js" name="c"><skipped>later</skipped></testcase>'
        '<testcase file="tests/a.test.js" name="d"><failure message="no"/></testcase></testsuite>'
    )
    d1 = artifact(tmp_path, "one", "unit", "success", files={"r.xml": one})
    d2 = artifact(tmp_path, "two", "unit", "failure", files={"r.xml": two})
    result = load_level("unit", [d1, d2])
    assert [(r.key, r.passed, r.failed, r.skipped) for r in result.rows] == [
        ("one: tests/a.test.js", 1, 0, 0),
        ("two: tests/a.test.js", 1, 1, 1),
    ]
    assert [c.row for c in result.failed] == ["two: tests/a.test.js"]
    assert [c.row for c in result.skipped] == ["two: tests/a.test.js"]


def test_artifact_rows_of_several_artifacts_are_named_by_id(tmp_path):
    truncated = (FIXTURES / "malformed" / "truncated.xml").read_text(encoding="utf-8")
    d1 = artifact(tmp_path, "one", "unit", "failure", files={"bad.xml": truncated})
    d2 = artifact(tmp_path, "two", "unit", "failure")
    d3 = tmp_path / "ci-tests-unit-three"
    d3.mkdir()
    result = load_level("unit", [d1, d2, d3])
    by_key = {r.key: r for r in result.rows}
    assert by_key["one: bad"].note.startswith("crashed (")
    assert [c.row for c in result.failed] == ["one: bad"]
    assert by_key["two"].note == NO_RESULTS_FAILED
    assert by_key["ci-tests-unit-three"].note.startswith("no outcome.json")


def test_expected_names_are_checked_per_artifact(tmp_path):
    xml = '<testsuite name="a"><testcase classname="a" name="t"/></testsuite>'
    d1 = artifact(tmp_path, "one", "unit", "success", expected=["a", "a"])
    d2 = artifact(tmp_path, "two", "unit", "success", expected=["a"], files={"r.xml": xml})
    result = load_level("unit", [d1, d2])
    by_key = {r.key: r for r in result.rows}
    assert by_key["two: a"].note == ""
    assert by_key["one: a"].note == "no results"
    assert [r.key for r in result.rows].count("one: a") == 1
    assert result.ok is False


def node_case(path: str) -> str:
    return f'<testsuites><testcase file="{path}" name="t"/></testsuites>'


def with_cwd(d: Path, cwd) -> Path:
    meta = json.loads((d / "outcome.json").read_text())
    meta["working-directory"] = cwd
    (d / "outcome.json").write_text(json.dumps(meta))
    return d


def test_absolute_row_names_lose_the_working_directory(tmp_path):
    d = artifact(tmp_path, "unit", "unit", "success", files={"r.xml": node_case("/w/r/proj/tests/a.test.js")})
    with_cwd(d, "/w/r/proj/")
    result = load_level("unit", [d], root="/w/r")
    assert [r.key for r in result.rows] == ["tests/a.test.js"]


def test_absolute_row_names_lose_the_root_without_a_working_directory(tmp_path):
    d = artifact(tmp_path, "unit", "unit", "success", files={"r.xml": node_case("/w/r/proj/tests/a.test.js")})
    result = load_level("unit", [d], root="/w/r")
    assert [r.key for r in result.rows] == ["proj/tests/a.test.js"]


def test_failed_entries_use_the_relative_name(tmp_path):
    xml = '<testsuites><testcase file="/w/r/t.js" name="t"><failure message="x"/></testcase></testsuites>'
    d = artifact(tmp_path, "unit", "unit", "failure", files={"r.xml": xml})
    result = load_level("unit", [d], root="/w/r/")
    assert [c.row for c in result.failed] == ["t.js"]


def test_windows_paths_are_made_relative(tmp_path):
    xml = node_case("C:\\w\\proj\\t.js")
    d = with_cwd(artifact(tmp_path, "unit", "unit", "success", files={"r.xml": xml}), "C:\\w\\proj")
    assert [r.key for r in load_level("unit", [d]).rows] == ["t.js"]


@pytest.mark.parametrize("cwd", [None, 5, "", "/", ["/w"]])
def test_unusable_working_directory_is_ignored(tmp_path, cwd):
    d = artifact(tmp_path, "unit", "unit", "success", files={"r.xml": node_case("/w/t.js")})
    with_cwd(d, cwd)
    assert [r.key for r in load_level("unit", [d]).rows] == ["/w/t.js"]
    assert [r.key for r in load_level("unit", [d], root="/").rows] == ["/w/t.js"]


def test_names_outside_the_bases_are_kept(tmp_path):
    xml = '<testsuites><testcase file="/wx/t.js" name="t"/><testcase classname="a\\b" name="u"/></testsuites>'
    d = with_cwd(artifact(tmp_path, "unit", "unit", "success", files={"r.xml": xml}), "/w")
    assert [r.key for r in load_level("unit", [d], root="/w").rows] == ["/wx/t.js", "a/b"]


def test_relative():
    assert relative("/w/a/b.py", ["/w/a", "/w"]) == "b.py"
    assert relative("/w/a/b.py", ["/w", "/w/a"]) == "a/b.py"
    assert relative("/w/a/b.py", ["", "/"]) == "/w/a/b.py"
    assert relative("C:\\x\\b.py", ["/w"]) == "C:/x/b.py"


def test_root_is_also_tried_resolved(tmp_path):
    real = tmp_path / "real"
    real.mkdir()
    (tmp_path / "link").symlink_to(real)
    d = artifact(tmp_path, "unit", "unit", "success", files={"r.xml": node_case(f"{real}/t.js")})
    assert [r.key for r in load_level("unit", [d], root=str(tmp_path / "link")).rows] == ["t.js"]


def test_level_suffix_dropped_from_the_id_prefix(tmp_path):
    xml = '<testsuites><testcase file="t.js" name="t"/></testsuites>'
    d1 = artifact(tmp_path, "example-node-unit", "unit", "success", files={"r.xml": xml})
    d2 = artifact(tmp_path, "example-python-unit", "unit", "failure")
    d3 = artifact(tmp_path, "other", "unit", "success", files={"r.xml": xml})
    result = load_level("unit", [d1, d2, d3])
    assert [r.key for r in result.rows] == ["example-node: t.js", "example-python", "other: t.js"]


def test_level_suffix_kept_when_ids_would_collapse(tmp_path):
    xml = '<testsuites><testcase file="t.js" name="t"/></testsuites>'
    d1 = artifact(tmp_path, "a-unit", "unit", "success", files={"r.xml": xml})
    d2 = artifact(tmp_path, "a", "unit", "success", files={"r.xml": xml})
    result = load_level("unit", [d1, d2])
    assert [r.key for r in result.rows] == ["a-unit: t.js", "a: t.js"]


def test_single_id_keeps_its_full_name_for_artifact_rows(tmp_path):
    d = artifact(tmp_path, "example-unit", "unit", "failure")
    assert [r.key for r in load_level("unit", [d]).rows] == ["example-unit"]


def test_failing_command_with_clean_xml_is_not_green(tmp_path):
    xml = '<testsuite name="S"><testcase classname="C" name="t"/></testsuite>'
    d = artifact(tmp_path, "unit", "unit", "failure", files={"r.xml": xml})
    result = load_level("unit", [d])
    notes = [r.note for r in result.rows]
    assert "command failed but no failing test was reported" in notes
    assert result.ok is False


@pytest.mark.parametrize("outcome", ["cancelled", "skipped", "", "weird"])
def test_any_outcome_but_success_is_a_failed_command(tmp_path, outcome):
    xml = '<testsuite name="S"><testcase classname="C" name="t"/></testsuite>'
    d = artifact(tmp_path, "unit", "unit", outcome, files={"r.xml": xml})
    assert load_level("unit", [d]).ok is False
    d2 = artifact(tmp_path, "empty", "unit", outcome)
    result = load_level("unit", [d2])
    assert result.rows[0].note == "no results: the command failed before writing any"
    assert result.ok is False


def test_missing_outcome_json_is_a_row_not_an_exception(tmp_path):
    d = tmp_path / "unit"
    write(d / "r.xml", '<testsuite name="S"><testcase classname="C" name="t"/></testsuite>')
    result = load_level("unit", [d])
    assert any(r.note.startswith("no outcome.json") for r in result.rows)
    assert result.ok is False


def test_unreadable_outcome_json_is_a_row(tmp_path):
    d = tmp_path / "unit"
    write(d / "outcome.json", "{not json")
    result = load_level("unit", [d])
    assert result.rows[0].note.startswith("no outcome.json")
    assert result.ok is False


@pytest.mark.parametrize("bad", ["a", 5, {"a": 1}, ["a", 3], [None]])
def test_invalid_expected_is_ignored_and_noted(tmp_path, bad):
    xml = '<testsuite name="s"><testcase classname="k" name="t"/></testsuite>'
    d = artifact(tmp_path, "unit", "unit", "success", files={"r.xml": xml})
    meta = json.loads((d / "outcome.json").read_text())
    meta["expected"] = bad
    (d / "outcome.json").write_text(json.dumps(meta))
    result = load_level("unit", [d])
    assert [r.key for r in result.rows] == ["k", "unit"]
    assert result.rows[1].note == "invalid expected list"
    assert result.ok is False  # a config error fails closed even when the command succeeded
    assert not any(r.key in ("a", "3", "5") for r in result.rows)


def test_expected_name_already_seen_is_not_duplicated(tmp_path):
    xml = '<testsuite name="a"><testcase classname="a" name="t"/></testsuite>'
    d = artifact(tmp_path, "unit", "unit", "success", expected=["a", "a"], files={"r.xml": xml})
    result = load_level("unit", [d])
    assert [r.key for r in result.rows] == ["a"]
    assert result.rows[0].note == ""


def test_bad_time_attribute_is_ignored(tmp_path):
    xml = '<testsuite name="s"><testcase classname="k" name="t" time="soon"/></testsuite>'
    (case,) = parse_junit(write(tmp_path / "r.xml", xml))
    assert case.time is None


@pytest.mark.parametrize("with_xml", [True, False])
def test_failed_command_stays_red_and_keeps_its_note_when_expected_is_invalid(tmp_path, with_xml):
    xml = '<testsuite name="s"><testcase classname="k" name="t"/></testsuite>'
    d = artifact(tmp_path, "unit", "unit", "failure", files={"r.xml": xml} if with_xml else None)
    meta = json.loads((d / "outcome.json").read_text())
    meta["expected"] = "oops"
    (d / "outcome.json").write_text(json.dumps(meta))
    result = load_level("unit", [d])
    (row,) = [r for r in result.rows if r.key == "unit"]
    assert row.note == (COMMAND_FAILED if with_xml else NO_RESULTS_FAILED)
    assert not result.ok


def test_expected_names_use_forward_slashes(tmp_path):
    xml = '<testsuites><testcase file="C:\\w\\p\\t.js" name="t"/></testsuites>'
    d = with_cwd(artifact(tmp_path, "unit", "unit", "success", files={"r.xml": xml}), "C:\\w")
    meta = json.loads((d / "outcome.json").read_text())
    meta["expected"] = ["p\\t.js"]
    (d / "outcome.json").write_text(json.dumps(meta))
    result = load_level("unit", [d])
    assert [(r.key, r.note) for r in result.rows] == [("p/t.js", "")]


EMPTY = '<testsuites><testsuite name="s"/></testsuites>'
SKIPPED = '<testsuite name="s"><testcase classname="k" name="t"><skipped/></testcase></testsuite>'
PASSED = '<testsuite name="s"><testcase classname="k" name="u"/></testsuite>'


@pytest.mark.parametrize("files", [{}, {"r.xml": EMPTY}])
def test_strict_fails_a_successful_run_without_tests(tmp_path, files):
    good = artifact(tmp_path, "a", "unit", "success", files={"r.xml": PASSED})
    silent = artifact(tmp_path, "b", "unit", "success", files=files)
    assert load_level("unit", [good, silent]).ok is True
    result = load_level("unit", [good, silent], strict=True)
    assert [(r.key, r.note) for r in result.rows if r.bad] == [("b", NO_RESULTS_PASSED)]


def test_strict_keeps_the_note_of_a_failed_or_malformed_run(tmp_path):
    failed = artifact(tmp_path, "a", "unit", "failure")
    malformed = artifact(tmp_path, "b", "unit", "success", files={"r.xml": "<oops"})
    result = load_level("unit", [failed, malformed], strict=True)
    assert result.rows[0].note == NO_RESULTS_FAILED
    assert result.rows[1].note.startswith("crashed") and len(result.rows) == 2


def test_strict_fails_an_expected_test_that_was_skipped(tmp_path):
    d = artifact(tmp_path, "a", "unit", "success", expected=["k"], files={"r.xml": SKIPPED})
    assert load_level("unit", [d]).ok is True
    assert [r.note for r in load_level("unit", [d], strict=True).rows] == [ALL_SKIPPED]
    write(d / "r2.xml", PASSED)
    assert load_level("unit", [d], strict=True).ok is True
    unlisted = artifact(tmp_path, "b", "unit", "success", files={"r.xml": SKIPPED})
    assert load_level("unit", [unlisted], strict=True).ok is True
