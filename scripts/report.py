"""Render the combined test and coverage report and decide whether the gates hold."""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import sys
from collections.abc import Iterable
from pathlib import Path

from cobertura import CoberturaError, FileCoverage, parse_cobertura, total
from junit import JunitError, LevelResult, Row, TestCase, load_level, parse_junit, relative
from markdown import cap_lines, cell

LEVELS = ("unit", "component", "integration")
GATE_KEYS = ("combined", *LEVELS)
MAX_LIST = 50
MAX_FILES = 500
MAX_MESSAGE = 300
ABSENT = "⏭️ not in this repository"
NO_RESULTS = "❌ no test results"
DASH = "–"
NO_DATA = "no coverage data"
UNREADABLE = "unreadable coverage data"
MERGE_FAILED = "⚠️ coverage merge failed or input unusable"
INCOMPLETE = " (coverage incomplete: level failed)"
ARTIFACT = re.compile(r"ci-tests-(unit|component|integration)-.+")
OK_NEEDS = ("success", "skipped")
# A needed job lists the levels it ran in this output (python.yml, node.yml and gradle.yml do).
LEVELS_OUTPUT = "test-levels"
LAYOUT = "every test artifact must be in its own ci-tests-<level>-<id> folder"

Coverage = dict[str, FileCoverage]
# coverage key -> (cell text, failure reason) for coverage that cannot be trusted
Broken = dict[str, tuple[str, str]]


def parse_gates(lines: str) -> dict[str, float]:
    """Parse "combined=100" style lines; keys are limited to combined and the levels."""
    gates: dict[str, float] = {}
    for raw in lines.splitlines():
        line = raw.strip()
        if not line:
            continue
        key, sep, value = line.partition("=")
        key = key.strip()
        if not sep or key not in GATE_KEYS:
            raise ValueError(f"invalid gate {line!r}: expected <{'|'.join(GATE_KEYS)}>=<percent>")
        try:
            number = float(value)
        except ValueError:
            raise ValueError(f"invalid gate {line!r}: {value.strip()!r} is not a number") from None
        if not 0 <= number <= 100:
            raise ValueError(f"invalid gate {line!r}: the percentage must be between 0 and 100")
        gates[key] = number
    return gates


def _pct(covered: int, count: int) -> str:
    """A percentage cut (not rounded) to one decimal, so 99.96% never shows as 100.0%."""
    if count == 0:
        return DASH
    return f"{math.floor(covered / count * 1000) / 10:.1f}%"


def _gate(value: float) -> str:
    return f"{value:g}%"


def _code(text: str) -> str:
    return cell(text).replace("`", "'")


def _time(seconds: float | None) -> str:
    return DASH if seconds is None else f"{seconds:.2f}s"


def _row_note(row: Row) -> str:
    return f" ({cell(row.note)})" if row.note else ""


def _summary_table(
    tests: dict[str, LevelResult | None],
    coverage: dict[str, Coverage | None],
    broken: Broken,
    gates: dict[str, float],
    expected: dict[str, list[str]],
    reasons: list[str],
) -> list[str]:
    out = [
        "| Level | Result | Passed | Failed | Skipped | Lines | Functions | Branches |",
        "| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for level in LEVELS:
        result = tests.get(level)
        if result is None:
            lines = DASH
            status = ABSENT
            if level in expected:
                status = NO_RESULTS
                jobs = ", ".join(expected[level])
                reasons.append(f"job {jobs} ran {level} tests, but the report found no {level} test results")
            if level in gates:
                reasons.append(f"{level} gate is set but there are no {level} test results")
            if level in broken:
                lines, reason = broken[level]
                reasons.append(reason)
            out.append(f"| {level} | {status} | {DASH} | {DASH} | {DASH} | {lines} | {DASH} | {DASH} |")
            continue
        if not result.ok:
            reasons.append(f"{level} tests failed")
        status = "✅ passed" if result.ok else "❌ failed"
        # A failed run may have stopped before writing coverage (Gradle skips the report task).
        incomplete = "" if result.ok else INCOMPLETE
        cov = coverage.get(level)
        counts = f"{result.passed_total} | {result.failed_total} | {result.skipped_total}"
        if level in broken:
            text, reason = broken[level]
            cells = f"{text} | {DASH} | {DASH}"
            reasons.append(reason)
        elif cov is None or total(cov.values()).lines_total == 0:
            cells = f"{NO_DATA}{incomplete} | {DASH} | {DASH}"
            if level in gates:
                reasons.append(f"{level} has no coverage data")
        else:
            t = total(cov.values())
            cells = " | ".join(
                (
                    _pct(t.lines_covered, t.lines_total) + incomplete,
                    _pct(t.functions_covered, t.functions_total),
                    _pct(t.branches_covered, t.branches_total),
                )
            )
            _check_gate(level, t, gates, reasons)
        out.append(f"| {level} | {status} | {counts} | {cells} |")
    out.append(_combined_row(coverage.get("combined"), broken.get("combined"), gates, reasons))
    return out


def _check_gate(name: str, t: FileCoverage, gates: dict[str, float], reasons: list[str]) -> bool | None:
    """Whether the lines meet the gate for name; None when there is no gate."""
    if name not in gates:
        return None
    met = t.lines_covered * 100 >= gates[name] * t.lines_total
    if not met:
        pct = _pct(t.lines_covered, t.lines_total)
        reasons.append(f"{name} line coverage {pct} is below the {_gate(gates[name])} gate")
    return met


def _combined_row(
    cov: Coverage | None, broken: tuple[str, str] | None, gates: dict[str, float], reasons: list[str]
) -> str:
    gated = "combined" in gates
    empty = f"{DASH} | {DASH} | {DASH}"
    if broken is not None:
        text, reason = broken
        reasons.append(reason)
        return f"| Combined | {DASH} | {empty} | {text} | {DASH} | {DASH} |"
    t = total(cov.values()) if cov is not None else None
    if t is None or t.lines_total == 0:
        if gated:
            reasons.append("combined has no coverage data")
        return f"| Combined | {DASH} | {empty} | {NO_DATA} | {DASH} | {DASH} |"
    met = _check_gate("combined", t, gates, reasons)
    if met is None:
        full = t.lines_covered == t.lines_total
        marker = "✅ 100%" if full else "⚠️ below the 100% standard"
    elif met:
        marker = f"✅ meets the {_gate(gates['combined'])} gate"
    else:
        marker = f"❌ below the {_gate(gates['combined'])} gate"
    lines = f"**{_pct(t.lines_covered, t.lines_total)}**"
    return (
        f"| Combined | {marker} | {empty} | {lines} | "
        f"{_pct(t.functions_covered, t.functions_total)} | {_pct(t.branches_covered, t.branches_total)} |"
    )


def _jobs(needs: dict[str, str], reasons: list[str]) -> list[str]:
    if all(result in OK_NEEDS for result in needs.values()):
        return []
    out = ["", "### Jobs", "", "| Job | Result |", "| --- | --- |"]
    for job, result in needs.items():
        icon = "⏭️" if result == "skipped" else "✅" if result == "success" else "❌"
        if result not in OK_NEEDS:
            reasons.append(f"job {' '.join(job.split())}: {result}")
        out.append(f"| {cell(job)} | {icon} {cell(result)} |")
    return out


def _problems(problems: list[str], reasons: list[str]) -> list[str]:
    if not problems:
        return []
    reasons.extend(problems)
    lines = cap_lines(
        [f"- {cell(problem)}" for problem in problems],
        MAX_LIST,
        f"… and {len(problems) - MAX_LIST} more not shown",
    )
    return ["", "### Problems", "", *lines]


def _case_lines(cases: list[TestCase]) -> list[str]:
    lines = []
    for case in cases:
        message = " ".join(case.message.split())
        if len(message) > MAX_MESSAGE:
            message = message[:MAX_MESSAGE] + "…"
        suffix = f": {cell(message)}" if message else ""
        lines.append(f"- **{cell(case.row)}** `{_code(case.name)}`{suffix}")
    return lines


def _case_section(heading: str, cases: list[TestCase]) -> list[str]:
    if not cases:
        return []
    lines = cap_lines(_case_lines(cases), MAX_LIST, f"… and {len(cases) - MAX_LIST} more not shown")
    return ["", f"#### {heading}", "", *lines]


def _level_section(level: str, result: LevelResult) -> list[str]:
    out = [
        "",
        f"### {level.capitalize()} tests",
        "",
        f"{result.passed_total} passed, {result.failed_total} failed, {result.skipped_total} skipped",
        "",
        "| Test | Passed | Failed | Skipped | Time |",
        "| --- | ---: | ---: | ---: | ---: |",
    ]
    for row in result.rows[:MAX_FILES]:
        out.append(
            f"| {cell(row.key)}{_row_note(row)} | {row.passed} | {row.failed} | {row.skipped} | {_time(row.time)} |"
        )
    if len(result.rows) > MAX_FILES:
        out += ["", f"… and {len(result.rows) - MAX_FILES} more rows not shown"]
    out += _case_section("Failed", result.failed)
    out += _case_section("Skipped", result.skipped)
    return out


def _file_table(coverage: dict[str, Coverage | None]) -> list[str]:
    columns = (*LEVELS, "combined")
    paths = sorted({path for cov in coverage.values() if cov for path in cov})
    if not paths:
        return []
    out = [
        "",
        "<details><summary>Lines covered per file</summary>",
        "",
        "| File | Unit | Component | Integration | Combined |",
        "| --- | ---: | ---: | ---: | ---: |",
    ]
    for path in paths[:MAX_FILES]:
        cells = []
        for column in columns:
            fc = (coverage.get(column) or {}).get(path)
            cells.append(DASH if fc is None else _pct(fc.lines_covered, fc.lines_total))
        out.append(f"| {cell(path)} | {' | '.join(cells)} |")
    if len(paths) > MAX_FILES:
        out += ["", f"… and {len(paths) - MAX_FILES} more files not shown"]
    out += ["", "</details>"]
    return out


def render(
    title: str,
    tests: dict[str, LevelResult | None],
    coverage: dict[str, Coverage | None],
    gates: dict[str, float],
    needs: dict[str, str],
    unreadable: Iterable[str] = (),
    merge_failed: Iterable[str] = (),
    expected: dict[str, list[str]] | None = None,
    problems: Iterable[str] = (),
) -> tuple[str, list[str]]:
    """Return the Markdown report and the failure reasons (empty means pass).

    `unreadable` names the coverage keys whose Cobertura file could not be parsed and
    `merge_failed` those whose coverage merge failed; both fail the report, gate or not.
    `expected` maps a level to the jobs that ran it: a level without results fails. Each of
    `problems` (such as an unexpected download layout) fails the report.
    """
    reasons: list[str] = []
    out = [f"## {cell(title)}", ""]
    broken: Broken = {key: (UNREADABLE, f"{key} coverage data is unreadable") for key in unreadable}
    broken.update({key: (MERGE_FAILED, f"coverage merge failed for {key}") for key in merge_failed})
    out += _summary_table(tests, coverage, broken, gates, expected or {}, reasons)
    out += _problems(list(problems), reasons)
    out += _jobs(needs, reasons)
    for level in LEVELS:
        result = tests.get(level)
        if result is not None:
            out += _level_section(level, result)
    out += _file_table(coverage)
    return "\n".join(out) + "\n", reasons


def normalise_path(path: str, root: str) -> str:
    """Make path relative to root when it lies under it; use forward slashes."""
    slashed = relative(path, [root, os.path.realpath(root)])
    while slashed.startswith("./"):
        slashed = slashed[2:]
    return slashed


def normalise(files: Coverage, root: str) -> Coverage:
    """Re-key coverage by root-relative path, merging files that end up with the same path."""
    merged: Coverage = {}
    for path, fc in files.items():
        key = normalise_path(path, root)
        target = merged.setdefault(key, FileCoverage(key))
        target.add(fc)
    return merged


def declared_levels(needs: dict) -> tuple[dict[str, list[str]], list[str]]:
    """The levels each successful needed job says it ran (its test-levels output), and problems.

    The output is a comma separated list of levels; empty items are skipped.
    """
    expected: dict[str, list[str]] = {}
    problems: list[str] = []
    for job, info in needs.items():
        if not isinstance(info, dict) or info.get("result") != "success":
            continue
        outputs = info.get("outputs")
        value = outputs.get(LEVELS_OUTPUT) if isinstance(outputs, dict) else None
        if not isinstance(value, str):
            continue
        for name in (part.strip() for part in value.split(",")):
            if name in LEVELS:
                expected.setdefault(name, []).append(str(job))
            elif name:
                problems.append(f"job {job} declares an unknown test level {name!r}")
    return expected, problems


def _load_tests(
    results: Path, root: str, planned: Iterable[str] = (), strict: bool = False
) -> tuple[dict[str, LevelResult | None], list[str]]:
    """The results of each level, and one problem per entry that is not a test artifact folder
    and per planned artifact whose folder is missing (a download that failed).

    Anything else, such as the files of a lone artifact extracted straight into results, would
    otherwise be ignored and its level reported as not in this repository.
    """
    grouped: dict[str, list[Path]] = {level: [] for level in LEVELS}
    problems = [
        f"artifact {name!r} was planned but its folder is missing after the download"
        for name in planned
        if not (results / name).is_dir()
    ]
    if results.is_dir():
        for sub in sorted(results.iterdir()):
            match = ARTIFACT.fullmatch(sub.name)
            if match and sub.is_dir():
                grouped[match.group(1)].append(sub)
            else:
                kind = "folder" if sub.is_dir() else "file"
                problems.append(f"unexpected {kind} {sub.name!r} in the downloaded test results: {LAYOUT}")
    tests = {
        level: load_level(level, dirs, root, strict) if dirs else None for level, dirs in grouped.items()
    }
    return tests, problems


def _has_test(directory: Path) -> bool:
    for file in directory.rglob("*.xml"):
        try:
            if parse_junit(file):
                return True
        except JunitError:
            continue  # reported with its level
    return False


def missing_results(results: Path, required: Iterable[str]) -> list[str]:
    """One problem per required test artifact that is absent or has no test case.

    Whatever became of the job that should have written it: a skipped job is no failure by itself.
    """
    problems = []
    for name in dict.fromkeys(required):
        if not ARTIFACT.fullmatch(name) or "/" in name:
            problems.append(f"required-results: {name!r} is not a name like ci-tests-<level>-<id>")
        elif not (results / name).is_dir():
            problems.append(f"the required test results {name!r} are not in this run")
        elif not _has_test(results / name):
            problems.append(f"the required test results {name!r} hold no test case")
    return problems


def _load_coverage(directory: Path, root: str) -> tuple[dict[str, Coverage | None], list[str]]:
    coverage: dict[str, Coverage | None] = {}
    unreadable: list[str] = []
    for key in (*LEVELS, "combined"):
        file = directory / key / "Cobertura.xml"
        coverage[key] = None
        if not file.is_file():
            continue
        try:
            coverage[key] = normalise(parse_cobertura(file), root)
        except CoberturaError:
            unreadable.append(key)
    return coverage, unreadable


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--title", required=True)
    parser.add_argument("--results", required=True, type=Path)
    parser.add_argument("--coverage", required=True, type=Path)
    parser.add_argument("--gates", default="")
    parser.add_argument("--needs", default="{}")
    parser.add_argument(
        "--coverage-failed", default="", help="comma separated coverage keys whose merge failed"
    )
    parser.add_argument(
        "--artifacts", default="", help="newline list of the planned test artifact names (artifact_plan.py)"
    )
    parser.add_argument(
        "--strict-results",
        default="false",
        choices=["true", "false"],
        help="true: fail a test run without any test case, and an expected test that was skipped",
    )
    parser.add_argument(
        "--required", default="", help="newline list of test artifact names that must hold a test"
    )
    parser.add_argument("--root", default=os.environ.get("GITHUB_WORKSPACE") or os.getcwd())
    args = parser.parse_args(argv)
    try:
        gates = parse_gates(args.gates)
        raw = json.loads(args.needs or "{}")
        if not isinstance(raw, dict):
            raise ValueError("--needs must be a JSON object")  # noqa: TRY004
        merge_failed = [key.strip() for key in args.coverage_failed.split(",") if key.strip()]
        for key in merge_failed:
            if key not in GATE_KEYS:
                raise ValueError(f"--coverage-failed: unknown coverage key {key!r}")
    except ValueError as err:
        parser.error(str(err))
    needs = {
        str(job): str(info.get("result") or "unknown") if isinstance(info, dict) else str(info)
        for job, info in raw.items()
    }
    coverage, unreadable = _load_coverage(args.coverage, args.root)
    planned = [name.strip() for name in args.artifacts.splitlines() if name.strip()]
    tests, layout = _load_tests(args.results, args.root, planned, args.strict_results == "true")
    expected, declared = declared_levels(raw)
    required = [name.strip() for name in args.required.splitlines() if name.strip()]
    problems = [*layout, *declared, *missing_results(args.results, required)]
    markdown, reasons = render(
        args.title, tests, coverage, gates, needs, unreadable, merge_failed, expected, problems
    )
    sys.stdout.write(markdown)
    for reason in reasons:
        print(f"::error::{' '.join(reason.split())}", file=sys.stderr)
    return 1 if reasons else 0


if __name__ == "__main__":
    sys.exit(main())
