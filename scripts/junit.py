"""Read JUnit XML results, grouped per test level."""

import json
import os
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from markdown import cell

Outcome = Literal["passed", "failed", "skipped"]

# QtTest reports these fixtures as test cases; they only matter when they go wrong.
QT_FIXTURES = frozenset({"initTestCase", "cleanupTestCase"})

NO_RESULTS_FAILED = "no results: the command failed before writing any"
NO_RESULTS_PASSED = "no results: the command succeeded but reported no test"
ALL_SKIPPED = "no results: expected, but every test was skipped"
COMMAND_FAILED = "command failed but no failing test was reported"
NO_OUTCOME = "no outcome.json: the test step did not finish"
INVALID_EXPECTED = "invalid expected list"
BAD_NOTES = ("crashed", "no results", "command failed", "no outcome.json", INVALID_EXPECTED)
MAX_DETAIL = 2000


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
        return self.failed > 0 or self.note.startswith(BAD_NOTES)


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


def _failure_message(case: ET.Element, element: ET.Element) -> str:
    """Message of a failure; add the test's own output when the message says too little."""
    message = _message(element)
    if len(message.split()) > 1:
        return message
    out = (case.findtext("system-out") or "").strip()
    if not out:
        return message
    return f"{message}\n{out[:MAX_DETAIL]}".strip()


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
                outcome, message = "failed", _failure_message(case, child)
                break
            if child.tag == "skipped":
                outcome, message = "skipped", _message(child)
        if name in QT_FIXTURES and outcome == "passed":
            continue
        cases.append(TestCase(row, name, outcome, message, _time(case.get("time"))))
    return cases


def relative(path: str, bases: list[str]) -> str:
    """Path relative to the first base it lies under; always with forward slashes.

    Empty bases and the filesystem root are ignored, so they never strip anything.
    """
    slashed = path.replace("\\", "/")
    for base in bases:
        base = base.replace("\\", "/").rstrip("/")
        if base and slashed.startswith(base + "/"):
            return slashed[len(base) + 1 :]
    return slashed


def _read_outcome(directory: Path) -> dict | None:
    """The directory's outcome.json, or None when it is missing or unusable."""
    try:
        meta = json.loads((directory / "outcome.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return meta if isinstance(meta, dict) else None


def _short_names(ids: set[str], level: str) -> dict[str, str]:
    """Names for the ids of one level without a trailing -<level>, unless two would collapse."""
    suffix = f"-{level}"
    short = {i: i.removesuffix(suffix) or i for i in ids}
    return short if len(set(short.values())) == len(ids) else {i: i for i in ids}


def load_level(
    level: str, artifact_dirs: list[Path], root: str | None = None, strict: bool = False
) -> LevelResult:
    """Combine the artifact directories of one test level into a LevelResult.

    Rows of different artifacts never merge: when the level has several artifact ids, every row
    and failed or skipped entry is named "<id>: <name>" (a trailing -<level> is dropped from the
    id). Absolute names lose the working directory recorded in outcome.json, else `root`.

    strict also fails an artifact without a single test case though its command succeeded, and
    an expected name whose tests were all skipped.
    """
    result = LevelResult(level)
    rows: dict[str, Row] = {}
    expected: list[str] = []
    metas = [(directory, _read_outcome(directory)) for directory in artifact_dirs]
    ids = {str(meta.get("id") or directory.name) if meta else directory.name for directory, meta in metas}
    several = len(ids) > 1
    names_of = _short_names(ids, level) if several else {i: i for i in ids}
    roots = [root, os.path.realpath(root)] if root else []

    def row_for(key: str) -> Row:
        if key not in rows:
            rows[key] = Row(key, 0, 0, 0, None)
        return rows[key]

    for directory, found in metas:
        missing = found is None
        meta = found or {}
        key = names_of[str(meta.get("id") or directory.name)]
        if missing:
            row_for(key).note = NO_OUTCOME
        command_ok = meta.get("outcome") == "success"
        failed_before = len(result.failed)
        reported = False
        cwd = meta.get("working-directory")
        bases = [cwd, *roots] if isinstance(cwd, str) else roots
        prefix = f"{key}: " if several else ""

        names = meta.get("expected")
        if names is None:
            names = []
        invalid_expected = not (isinstance(names, list) and all(isinstance(n, str) for n in names))
        if not invalid_expected:
            for name in names:
                label = prefix + name.replace("\\", "/")
                if label not in expected:
                    expected.append(label)
        files = sorted(directory.rglob("*.xml"))
        if not files and not command_ok and not missing:
            row_for(key).note = row_for(key).note or NO_RESULTS_FAILED
        for file in files:
            try:
                cases = parse_junit(file)
            except JunitError as err:
                reported = True
                row = row_for(prefix + file.stem)
                row.failed += 1
                row.note = f"crashed ({cell(str(err))})"
                result.failed.append(TestCase(row.key, file.name, "failed", str(err)))
                continue
            reported = reported or bool(cases)
            for case in cases:
                case.row = prefix + relative(case.row, bases)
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

        if files and not command_ok and len(result.failed) == failed_before and not missing:
            row_for(key).note = row_for(key).note or COMMAND_FAILED
        if strict and command_ok and not reported:
            row_for(key).note = row_for(key).note or NO_RESULTS_PASSED
        if invalid_expected:  # last, so a command-failure note is never masked
            row_for(key).note = row_for(key).note or INVALID_EXPECTED

    for name in expected:
        if name not in rows:
            rows[name] = Row(name, 0, 0, 0, None, "no results")
        elif strict and rows[name].skipped and not rows[name].passed and not rows[name].failed:
            rows[name].note = rows[name].note or ALL_SKIPPED
    result.rows = list(rows.values())
    return result
