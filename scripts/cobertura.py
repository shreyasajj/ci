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


def _hits(line: ET.Element) -> int:
    try:
        return int(float(line.get("hits", "0")))
    except ValueError:
        return 0


def _class_coverage(cls: ET.Element, path: str) -> FileCoverage:
    fc = FileCoverage(path)
    lines = cls.find("lines")
    for line in lines if lines is not None else ():
        fc.lines_total += 1
        if _hits(line) > 0:
            fc.lines_covered += 1
        match = _CONDITION.search(line.get("condition-coverage", ""))
        if line.get("branch") == "true" and match:
            fc.branches_covered += int(match.group(1))
            fc.branches_total += int(match.group(2))
    methods = cls.find("methods")
    for method in methods if methods is not None else ():
        fc.functions_total += 1
        if any(_hits(line) > 0 for line in method.iter("line")):
            fc.functions_covered += 1
    return fc


def parse_cobertura(path: Path) -> dict[str, FileCoverage]:
    """Return coverage keyed by class `filename`; classes of one file are summed."""
    files: dict[str, FileCoverage] = {}
    for cls in ET.parse(path).getroot().iter("class"):
        filename = cls.get("filename")
        if not filename:
            continue
        files.setdefault(filename, FileCoverage(filename)).add(_class_coverage(cls, filename))
    return files


def total(files: Iterable[FileCoverage]) -> FileCoverage:
    result = FileCoverage("(total)")
    for fc in files:
        result.add(fc)
    return result
