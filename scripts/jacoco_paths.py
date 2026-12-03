"""Point the source files of a JaCoCo XML report (JaCoCo or Kover) at their paths.

JaCoCo names a source file only by its package and file name (`example` + `Text.kt`), so
ReportGenerator, which looks it up under the workspace, reports it as `Text.kt`. This finds each
file under the Gradle module the report belongs to (the directory holding its `build`
directory) and writes the path relative to the workspace into the report, which ReportGenerator
then resolves. Files that can't be found, or are found more than once outside `src/main`, keep
their name. Other files, such as Cobertura or LCOV, are left alone.
"""

import argparse
import os
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

SKIPPED_DIRS = {"build", ".gradle", ".git", "node_modules"}


def module_dir(report: Path) -> Path:
    """Return the directory that holds the report's `build` directory, else the report's own."""
    parts = report.parent.parts
    if "build" in parts:
        index = len(parts) - 1 - parts[::-1].index("build")
        return Path(*parts[:index])
    return report.parent


def index_sources(module: Path) -> dict[str, list[str]]:
    """Map each file name under module to its paths, skipping build output."""
    index: dict[str, list[str]] = {}
    for current, dirs, files in os.walk(module):
        dirs[:] = sorted(d for d in dirs if d not in SKIPPED_DIRS)
        for name in files:
            index.setdefault(name, []).append(os.path.join(current, name))
    return index


def find_source(index: dict[str, list[str]], package: str, name: str) -> str | None:
    suffix = f"/{package}/{name}" if package else f"/{name}"
    matches = [path for path in index.get(name, []) if Path(path).as_posix().endswith(suffix)]
    if len(matches) > 1:
        matches = [path for path in matches if "/src/main/" in Path(path).as_posix()]
    return matches[0] if len(matches) == 1 else None


def shown_path(path: str, workspace: str) -> str:
    absolute = os.path.abspath(path)
    if os.path.commonpath([absolute, workspace]) == workspace:
        return Path(os.path.relpath(absolute, workspace)).as_posix()
    return Path(absolute).as_posix()


def rewrite(report: Path, target: Path, workspace: Path) -> int:
    """Write report to target with resolved source paths; return how many were resolved.

    Nothing is written when report is not a JaCoCo XML report.
    """
    try:
        tree = ET.parse(report)
    except (ET.ParseError, UnicodeDecodeError):
        return 0
    root = tree.getroot()
    if root.tag != "report" or root.get("name") is None:
        return 0
    index = index_sources(module_dir(Path(os.path.abspath(report))))
    base = os.path.abspath(workspace)
    resolved = 0
    for package in root.iter("package"):
        package_name = package.get("name", "")
        targets = [(c, "sourcefilename") for c in package.findall("class")]
        targets += [(s, "name") for s in package.findall("sourcefile")]
        for element, attribute in targets:
            name = element.get(attribute)
            if name is None:
                continue
            found = find_source(index, package_name, name)
            if found is not None:
                element.set(attribute, shown_path(found, base))
                resolved += 1
    tree.write(target, encoding="UTF-8", xml_declaration=True)
    return resolved


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report", type=Path)
    parser.add_argument("--output", type=Path, help="default: rewrite the report in place")
    parser.add_argument(
        "--workspace",
        type=Path,
        default=Path(os.environ.get("GITHUB_WORKSPACE") or "."),
        help="paths are written relative to it; default: $GITHUB_WORKSPACE, else the current directory",
    )
    args = parser.parse_args(argv)
    resolved = rewrite(args.report, args.output or args.report, args.workspace)
    print(f"{args.report}: {resolved} source paths resolved")
    return 0


if __name__ == "__main__":
    sys.exit(main())
