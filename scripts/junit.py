"""Read JUnit XML results, grouped per test level."""

import json
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from markdown import cell

Outcome = Literal["passed", "failed", "skipped"]

# QtTest reports these fixtures as test cases; they only matter when they go wrong.
QT_FIXTURES = frozenset({"initTestCase", "cleanupTestCase"})

NO_RESULTS_FAILED = "no results: the command failed before writing any"


class JunitError(Exception):
    """A JUnit file or outcome.json could not be read."""


@dataclass
class TestCase:
    __test__ = False  # not a pytest class

    row: str
    name: str
    outcome: Outcome
    message: str
    time: float | None = None


@dataclass
class Row:
    key: str
    passed: int
    failed: int
    skipped: int
    time: float | None
    note: str = ""

    @property
    def bad(self) -> bool:
        return self.failed > 0 or self.note.startswith(("crashed", "no results"))


@dataclass
class LevelResult:
    level: str
    rows: list[Row] = field(default_factory=list)
    failed: list[TestCase] = field(default_factory=list)
    skipped: list[TestCase] = field(default_factory=list)

    @property
    def passed_total(self) -> int:
        return sum(r.passed for r in self.rows)

    @property
    def failed_total(self) -> int:
        return sum(r.failed for r in self.rows)

    @property
    def skipped_total(self) -> int:
        return sum(r.skipped for r in self.rows)

    @property
    def ok(self) -> bool:
        return self.failed_total == 0 and not any(r.bad for r in self.rows)


def _time(value: str | None) -> float | None:
    try:
        return float(value) if value else None
    except ValueError:
        return None


def _message(element: ET.Element) -> str:
    return element.get("message") or (element.text or "").strip()


def _cases(element: ET.Element, suite: str):
    for child in element:
        if child.tag == "testsuite":
            yield from _cases(child, child.get("name") or suite)
        elif child.tag == "testsuites":
            yield from _cases(child, suite)
        elif child.tag == "testcase":
            yield child, suite


def parse_junit(path: Path) -> list[TestCase]:
    """Parse one JUnit file; raise JunitError when it is not well-formed XML."""
    try:
        root = ET.parse(path).getroot()
    except (ET.ParseError, OSError) as err:
        raise JunitError(str(err)) from err
    cases: list[TestCase] = []
    holder = ET.Element("holder")
    holder.append(root)
    for case, suite in _cases(holder, ""):
        name = case.get("name") or ""
        row = case.get("file") or case.get("classname") or suite
        outcome: Outcome = "passed"
        message = ""
        for child in case:
            if child.tag in ("failure", "error"):
                outcome, message = "failed", _message(child)
                break
            if child.tag == "skipped":
                outcome, message = "skipped", _message(child)
        if name in QT_FIXTURES and outcome == "passed":
            continue
        cases.append(TestCase(row, name, outcome, message, _time(case.get("time"))))
    return cases


def _read_outcome(directory: Path) -> dict:
    try:
        meta = json.loads((directory / "outcome.json").read_text(encoding="utf-8"))
    except (OSError, ValueError) as err:
        raise JunitError(f"{directory}: cannot read outcome.json ({err})") from err
    if not isinstance(meta, dict):
        raise JunitError(f"{directory}: outcome.json is not an object")
    return meta


def load_level(level: str, artifact_dirs: list[Path]) -> LevelResult:
    """Combine the artifact directories of one test level into a LevelResult."""
    result = LevelResult(level)
    rows: dict[str, Row] = {}
    expected: list[str] = []

    def row_for(key: str) -> Row:
        if key not in rows:
            rows[key] = Row(key, 0, 0, 0, None)
        return rows[key]

    for directory in artifact_dirs:
        meta = _read_outcome(directory)
        for name in meta.get("expected") or []:
            if name not in expected:
                expected.append(name)
        files = sorted(directory.rglob("*.xml"))
        if not files and meta.get("outcome") == "failure":
            key = str(meta.get("id") or directory.name)
            row_for(key).note = NO_RESULTS_FAILED
        for file in files:
            try:
                cases = parse_junit(file)
            except JunitError as err:
                row = row_for(file.stem)
                row.failed += 1
                row.note = f"crashed ({cell(str(err))})"
                result.failed.append(TestCase(file.stem, file.name, "failed", str(err)))
                continue
            for case in cases:
                row = row_for(case.row)
                if case.time is not None:
                    row.time = (row.time or 0.0) + case.time
                if case.outcome == "passed":
                    row.passed += 1
                elif case.outcome == "failed":
                    row.failed += 1
                    result.failed.append(case)
                else:
                    row.skipped += 1
                    result.skipped.append(case)

    for name in expected:
        if name not in rows:
            rows[name] = Row(name, 0, 0, 0, None, "no results")
    result.rows = list(rows.values())
    return result
