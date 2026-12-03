"""Parse Cobertura XML (as written by ReportGenerator) into per-file coverage."""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

_CONDITION = re.compile(r"\((\d+)/(\d+)\)")


@dataclass
class FileCoverage:
    path: str
    lines_covered: int = 0
    lines_total: int = 0
    branches_covered: int = 0
    branches_total: int = 0
    functions_covered: int = 0
    functions_total: int = 0

    def add(self, other: FileCoverage) -> None:
        self.lines_covered += other.lines_covered
        self.lines_total += other.lines_total
        self.branches_covered += other.branches_covered
        self.branches_total += other.branches_total
        self.functions_covered += other.functions_covered
        self.functions_total += other.functions_total


class CoberturaError(ValueError):
    """The Cobertura file is missing or is not valid XML."""


def _hits(line: ET.Element) -> int:
    try:
        return int(float(line.get("hits", "0")))
    except ValueError:
        return 0


class _FileAccumulator:
    """Collects the classes of one file, counting each line and function once."""

    def __init__(self) -> None:
        # line number -> [hits, branches_covered, branches_total]
        self.lines: dict[str, list[int]] = {}
        # (name, signature) -> covered
        self.functions: dict[tuple[str, str], bool] = {}

    def add_class(self, cls: ET.Element) -> None:
        lines = cls.find("lines")
        for line in lines if lines is not None else ():
            covered = total_ = 0
            match = _CONDITION.search(line.get("condition-coverage", ""))
            if line.get("branch") == "true" and match:
                covered, total_ = int(match.group(1)), int(match.group(2))
            entry = self.lines.setdefault(line.get("number", ""), [0, 0, 0])
            entry[0] = max(entry[0], _hits(line))
            if covered > entry[1] or (covered == entry[1] and total_ > entry[2]):
                entry[1], entry[2] = covered, total_
        methods = cls.find("methods")
        for method in methods if methods is not None else ():
            method_lines = list(method.iter("line"))
            if not method_lines:
                # ReportGenerator gives a JaCoCo method whose first line belongs to another
                # method (a Kotlin lambda on the same line) an empty <lines />; it is not code.
                continue
            key = (method.get("name", ""), method.get("signature", ""))
            hit = any(_hits(line) > 0 for line in method_lines)
            self.functions[key] = self.functions.get(key, False) or hit

    def result(self, path: str) -> FileCoverage:
        return FileCoverage(
            path,
            lines_covered=sum(1 for e in self.lines.values() if e[0] > 0),
            lines_total=len(self.lines),
            branches_covered=sum(e[1] for e in self.lines.values()),
            branches_total=sum(e[2] for e in self.lines.values()),
            functions_covered=sum(self.functions.values()),
            functions_total=len(self.functions),
        )


def parse_cobertura(path: Path) -> dict[str, FileCoverage]:
    """Return coverage keyed by class `filename`; classes of one file are merged."""
    try:
        root = ET.parse(path).getroot()
    except (ET.ParseError, OSError) as exc:
        raise CoberturaError(f"cannot read Cobertura file {path}: {exc}") from exc
    accumulators: dict[str, _FileAccumulator] = {}
    for cls in root.iter("class"):
        filename = cls.get("filename")
        if filename:
            accumulators.setdefault(filename, _FileAccumulator()).add_class(cls)
    return {name: acc.result(name) for name, acc in accumulators.items()}


def total(files: Iterable[FileCoverage]) -> FileCoverage:
    result = FileCoverage("(total)")
    for fc in files:
        result.add(fc)
    return result
