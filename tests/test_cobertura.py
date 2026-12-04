from pathlib import Path

import pytest
from cobertura import CoberturaError, FileCoverage, parse_cobertura, total

FIXTURES = Path(__file__).parent / "fixtures" / "cobertura"


def totals(name: str) -> FileCoverage:
    return total(parse_cobertura(FIXTURES / name).values())


def as_tuple(fc: FileCoverage) -> tuple[int, ...]:
    return (
        fc.lines_covered,
        fc.lines_total,
        fc.branches_covered,
        fc.branches_total,
        fc.functions_covered,
        fc.functions_total,
    )


# Expected values are the numbers ReportGenerator 5.6.1 printed in its own
# TextSummary for the same input.
def test_parse_reportgenerator_from_coveragepy():
    files = parse_cobertura(FIXTURES / "reportgenerator_coveragepy.xml")
    assert sorted(files) == [
        "py/pkg/__init__.py",
        "py/pkg/calc.py",
        "py/pkg/never.py",
    ]
    # coverage.py has no per-method data, so ReportGenerator reports 0 methods.
    assert as_tuple(totals("reportgenerator_coveragepy.xml")) == (6, 16, 1, 4, 0, 0)
    assert files["py/pkg/never.py"].lines_covered == 0


def test_parse_reportgenerator_from_lcov():
    assert as_tuple(totals("reportgenerator_lcov.xml")) == (2, 6, 1, 4, 2, 4)


def test_parse_reportgenerator_from_jacoco():
    files = parse_cobertura(FIXTURES / "reportgenerator_jacoco.xml")
    assert sorted(files) == [
        "java/src/main/java/demo/Calc.java",
        "java/src/main/java/demo/Never.java",
    ]
    assert as_tuple(totals("reportgenerator_jacoco.xml")) == (4, 10, 1, 4, 3, 6)


def test_classes_of_one_file_are_summed():
    files = parse_cobertura(FIXTURES / "two_classes_one_file.xml")
    assert list(files) == ["src/Outer.java"]
    assert as_tuple(files["src/Outer.java"]) == (3, 6, 1, 2, 2, 4)


def test_untouched_file_counts_as_zero():
    files = parse_cobertura(FIXTURES / "untouched_file.xml")
    fc = files["pkg/never.py"]
    assert fc.lines_covered == 0
    assert fc.lines_total > 0
    assert (fc.branches_covered, fc.branches_total) == (0, 2)
    assert (fc.functions_covered, fc.functions_total) == (0, 1)


def test_total_of_empty_is_zero():
    result = total([])
    assert result.path == "(total)"
    assert as_tuple(result) == (0, 0, 0, 0, 0, 0)


def test_overlapping_lines_across_classes_counted_once():
    files = parse_cobertura(FIXTURES / "overlapping_lines.xml")
    # Lines 1 and 2 appear in both classes: max hits wins, the better
    # condition-coverage wins, and method run()/() is one function.
    assert as_tuple(files["src/Outer.java"]) == (3, 4, 1, 2, 1, 1)


@pytest.mark.parametrize("name", ["empty.xml", "missing.xml"])
def test_malformed_input_raises_with_path(name):
    path = FIXTURES / name
    with pytest.raises(CoberturaError, match=name):
        parse_cobertura(path)


def test_unparseable_hits_count_as_uncovered(tmp_path):
    xml = tmp_path / "c.xml"
    xml.write_text(
        '<coverage><packages><package><classes><class filename="a.py"><lines>'
        '<line number="1" hits="lots"/><line number="2" hits="3"/>'
        "</lines></class></classes></package></packages></coverage>"
    )
    fc = parse_cobertura(xml)["a.py"]
    assert (fc.lines_covered, fc.lines_total) == (1, 2)


def test_class_without_filename_is_ignored(tmp_path):
    xml = tmp_path / "c.xml"
    xml.write_text(
        '<coverage><packages><package><classes><class name="anon"><lines>'
        '<line number="1" hits="1"/></lines></class>'
        '<class filename="b.py"><lines><line number="1" hits="1"/></lines></class>'
        "</classes></package></packages></coverage>"
    )
    assert list(parse_cobertura(xml)) == ["b.py"]


def test_methods_without_lines_are_not_functions():
    # ReportGenerator 5 output for a Kotlin JaCoCo report: `initials` and its lambda start on the
    # same line, so the lambda gets the line and `initials` an empty <lines />.
    files = parse_cobertura(FIXTURES / "reportgenerator_kotlin.xml")
    assert as_tuple(files["/w/ws/examples/gradle/src/main/kotlin/example/Text.kt"]) == (2, 2, 2, 2, 2, 2)
