"""Check the downloaded coverage files before ReportGenerator merges them.

ReportGenerator skips a file it cannot read and still succeeds, so a broken file would make a
level's coverage look better than it is. Every file under <dir>/*/* (what the merges read) must
be a format ReportGenerator reads: XML with a known root or LCOV. ReportGenerator has no JSON
parser, so JSON coverage (Istanbul's coverage-final.json) is unusable. A bad file marks its level
and combined as failed; the keys go to the `failed` step output.
"""

import argparse
import os
import re
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

# Root elements of the XML coverage formats ReportGenerator reads: Cobertura, Clover and NCover
# (coverage), JaCoCo (report), OpenCover (CoverageSession), dotCover (Root), Visual Studio
# (CoverageDSPriv, results).
XML_ROOTS = frozenset({"coverage", "report", "CoverageSession", "Root", "CoverageDSPriv", "results"})
ARTIFACT = re.compile(r"ci-coverage-(unit|component|integration)-.+")
LEVELS = ("unit", "component", "integration")
NO_JSON = "ReportGenerator cannot read JSON coverage; use an lcov or cobertura reporter"


def escape(text: str) -> str:
    """Escape text for a workflow command such as ::error::."""
    return text.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")


def _xml(path: Path) -> str | None:
    try:
        root = ET.parse(path).getroot()
    except (ET.ParseError, OSError):
        return "not well-formed XML"
    tag = root.tag.rpartition("}")[2]
    return None if tag in XML_ROOTS else f"unknown coverage format <{tag}>"


def check_file(path: Path) -> str | None:
    """Why path is not a usable coverage file, or None when it is."""
    if path.suffix == ".xml":
        return _xml(path)
    if path.suffix == ".json":
        return NO_JSON
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as err:
        return f"unreadable ({err})"
    if any(line.startswith("SF:") for line in text.splitlines()):
        return None
    return "no SF: record"


def check_dir(directory: Path) -> tuple[list[str], list[str]]:
    """The coverage keys that must count as failed, and one error per bad file."""
    bad_levels: set[str] = set()
    errors: list[str] = []
    for file in sorted(directory.glob("*/*")):
        if not file.is_file():
            continue
        reason = check_file(file)
        if reason is None:
            continue
        errors.append(f"coverage file {file.parent.name}/{file.name} is not usable: {reason}")
        match = ARTIFACT.fullmatch(file.parent.name)
        if match:
            bad_levels.add(match.group(1))
    failed = [level for level in LEVELS if level in bad_levels]
    return (failed + ["combined"]) if errors else failed, errors


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dir", required=True, type=Path, help="the downloaded coverage artifacts")
    parser.add_argument("--output", default=os.environ.get("GITHUB_OUTPUT"), help="default: $GITHUB_OUTPUT")
    args = parser.parse_args(argv)
    failed, errors = check_dir(args.dir)
    for error in errors:
        print(f"::error::{escape(error)}", file=sys.stderr)
    line = f"failed={','.join(failed)}\n"
    if args.output:
        with open(args.output, "a", encoding="utf-8") as handle:
            handle.write(line)
    else:
        sys.stdout.write(line)
    return 0


if __name__ == "__main__":
    sys.exit(main())
