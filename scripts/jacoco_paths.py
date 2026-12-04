"""Point the source files of a JaCoCo XML report (JaCoCo or Kover) at their paths.

JaCoCo names a source file only by its package and file name (`example` + `Text.kt`), so
ReportGenerator, which looks it up under the workspace, reports it as `Text.kt`. This finds each
file in the Gradle build the report belongs to and writes the path relative to the workspace into
the report, which ReportGenerator then resolves.

The search covers the Gradle root (the nearest directory above the report, within the workspace,
that holds settings.gradle(.kts)), so aggregated reports of a separate subproject resolve too.
A file is matched by `<package dir>/<file name>`; failing that, by a file under a
`src/<set>/<language>/` root whose directory is a trailing part of the package (Kotlin may omit
the common root package directory), never by a file of another package. Among several matches,
those in the report's own module win, then those under `src/main/`. Files that stay unresolved or
ambiguous keep their name and get a `::warning::`. Other files, such as Cobertura or LCOV, are
left alone.
"""

import argparse
import os
import sys
import xml.etree.ElementTree as ET
from collections.abc import Callable
from pathlib import Path

SKIPPED_DIRS = {".gradle", ".git", "node_modules"}
GRADLE_FILES = ("build.gradle", "build.gradle.kts", "settings.gradle", "settings.gradle.kts")
SETTINGS_FILES = ("settings.gradle", "settings.gradle.kts")

_INDEX_CACHE: dict[tuple[str, str], dict[str, list[str]]] = {}


def module_dir(report: Path) -> Path:
    """Return the directory that holds the report's `build` directory, else the report's own."""
    parts = report.parent.parts
    if "build" in parts:
        index = len(parts) - 1 - parts[::-1].index("build")
        return Path(*parts[:index])
    return report.parent


def _inside(path: str, base: str) -> bool:
    return os.path.commonpath([path, base]) == base


def gradle_root(module: str, workspace: str) -> str:
    """Return the nearest directory from module up to the workspace holding settings.gradle(.kts).

    Without one (or outside the workspace) the module itself is the root.
    """
    if not _inside(module, workspace):
        return module
    current = module
    while True:
        if any(os.path.isfile(os.path.join(current, name)) for name in SETTINGS_FILES):
            return current
        if current == workspace:
            return module
        current = os.path.dirname(current)


def _is_build_output(parent: str, name: str, module: str) -> bool:
    if name != "build":
        return False
    return parent == module or any(os.path.isfile(os.path.join(parent, f)) for f in GRADLE_FILES)


def index_sources(root: str, module: str) -> dict[str, list[str]]:
    """Map each file name under root to its paths, skipping Gradle build output. Cached."""
    key = (root, module)
    if key not in _INDEX_CACHE:
        index: dict[str, list[str]] = {}
        for current, dirs, files in os.walk(root):
            dirs[:] = sorted(
                d for d in dirs if d not in SKIPPED_DIRS and not _is_build_output(current, d, module)
            )
            for name in files:
                index.setdefault(name, []).append(os.path.join(current, name))
        _INDEX_CACHE[key] = index
    return _INDEX_CACHE[key]


def _prefer(matches: list[str], keep: Callable[[str], bool]) -> list[str]:
    return [path for path in matches if keep(path)] or matches


def _package_dirs(path: str) -> list[tuple[str, ...]]:
    """Directories of path below each `src/<set>/<language>/` source root it could sit in."""
    parts = Path(path).parts[:-1]
    return [parts[i + 3 :] for i, part in enumerate(parts) if part == "src" and i + 3 <= len(parts)]


def _exact(path: str, package: tuple[str, ...]) -> bool:
    if package:
        return Path(path).parts[-1 - len(package) : -1] == package
    return () in _package_dirs(path)


def _omitted_root(path: str, package: tuple[str, ...]) -> bool:
    """Kotlin may drop a common root: org/acme/text may live in text/, acme/text/ or the root."""
    return any(
        len(dirs) < len(package) and package[len(package) - len(dirs) :] == dirs
        for dirs in _package_dirs(path)
    )


def _single(matches: list[str], module: str) -> str | None:
    if len(matches) > 1:
        matches = _prefer(matches, lambda path: _inside(path, module))
    if len(matches) > 1:
        matches = _prefer(matches, lambda path: "/src/main/" in Path(path).as_posix())
    return matches[0] if len(matches) == 1 else None


def find_source(index: dict[str, list[str]], package: str, name: str, module: str) -> str | None:
    """Return the one path for package/name, or None when there is none or no single best one.

    Exact package directories win. A file whose directory is only a trailing part of the package
    (or the source root) counts when there is no exact match, and makes an exact match in another
    module ambiguous when it sits in the report's own module.
    """
    candidates = index.get(name, [])
    parts = tuple(p for p in package.split("/") if p)
    exact = [path for path in candidates if _exact(path, parts)]
    fallback = [path for path in candidates if path not in exact and _omitted_root(path, parts)]
    own_exact = [path for path in exact if _inside(path, module)]
    own_fallback = [path for path in fallback if _inside(path, module)]
    if exact and not own_exact and own_fallback:
        return None
    return _single(exact or fallback, module)


def shown_path(path: str, workspace: str) -> str:
    if _inside(path, workspace):
        return Path(os.path.relpath(path, workspace)).as_posix()
    return Path(path).as_posix()


def is_jacoco(report: Path) -> bool:
    """Tell from the root element alone whether report is a JaCoCo XML report."""
    try:
        with open(report, "rb") as handle:
            _, element = next(ET.iterparse(handle, events=("start",)))
    except (ET.ParseError, UnicodeDecodeError, StopIteration):
        return False
    return element.tag == "report" and element.get("name") is not None


def rewrite(report: Path, target: Path, workspace: Path) -> int:
    """Write report to target with resolved source paths; return how many were resolved.

    Nothing is written when report is not a JaCoCo XML report.
    """
    if not is_jacoco(report):
        return 0
    tree = ET.parse(report)
    base = os.path.abspath(workspace)
    module = str(module_dir(Path(os.path.abspath(report))))
    index = index_sources(gradle_root(module, base), module)
    resolved = 0
    warned: set[tuple[str, str]] = set()
    for package in tree.getroot().iter("package"):
        package_name = package.get("name", "")
        targets = [(c, "sourcefilename") for c in package.findall("class")]
        targets += [(s, "name") for s in package.findall("sourcefile")]
        for element, attribute in targets:
            name = element.get(attribute)
            if name is None:
                continue
            found = find_source(index, package_name, name, module)
            if found is not None:
                element.set(attribute, shown_path(found, base))
                resolved += 1
            elif (package_name, name) not in warned:
                warned.add((package_name, name))
                shown = f"{package_name}/{name}" if package_name else name
                print(f"::warning::{report}: source file {shown} not found or ambiguous; it stays {name}")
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
