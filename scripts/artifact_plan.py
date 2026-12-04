"""Plan the report's artifact downloads so every artifact lands in a folder named after it.

actions/download-artifact extracts the artifacts into <path>/<name>/ only when more than one
matches; a lone artifact is extracted straight into <path>. So the report lists the run's
artifacts itself and downloads them by id: several into <path> (one folder each), a single one
into <path>/<name>. The layout is then the same for one artifact and for many.

--listing holds one `<id>\\t<name>` line per artifact of the run (from the REST API). Like
download-artifact, only the newest artifact of each name counts (re-runs upload the name again).
Artifacts of other kinds are skipped before their names are checked, so an unrelated artifact can
never fail the report. The planned names go to `<kind>-names`, so the report can check that each
one's folder is there after the download (download-artifact only warns about a missing id).
"""

import argparse
import os
import sys

KINDS = (("tests", "ci-tests-", "tests"), ("coverage", "ci-coverage-", "coverage-in"))
PREFIXES = tuple(prefix for _, prefix, _ in KINDS)
DELIMITER = "CI_ARTIFACT_NAMES"


def parse_listing(text: str) -> list[tuple[int, str]]:
    """The (id, name) pairs of the listing lines of the report's kinds; other lines are skipped."""
    artifacts = []
    for number, raw in enumerate(text.splitlines(), start=1):
        line = raw.strip(" \r")
        if not line:
            continue
        artifact_id, tab, name = line.partition("\t")
        name = name.strip()
        if not tab or not artifact_id.isdigit():
            raise ValueError(f"artifact listing line {number} is not `<id><tab><name>`: {line!r}")
        if not name.startswith(PREFIXES):
            continue
        if any(char in name for char in "/\\\t"):
            raise ValueError(f"artifact listing line {number}: {name!r} cannot be a folder name")
        artifacts.append((int(artifact_id), name))
    return artifacts


def latest(artifacts: list[tuple[int, str]]) -> dict[str, int]:
    """The newest (highest) id of each name."""
    newest: dict[str, int] = {}
    for artifact_id, name in artifacts:
        newest[name] = max(artifact_id, newest.get(name, artifact_id))
    return newest


def plan(artifacts: list[tuple[int, str]], prefix: str, directory: str) -> tuple[str, str, list[str]]:
    """The comma separated ids to download, the download path and the names, for names with prefix."""
    matched = sorted(
        (artifact_id, name) for name, artifact_id in latest(artifacts).items() if name.startswith(prefix)
    )
    ids = ",".join(str(artifact_id) for artifact_id, _ in matched)
    names = [name for _, name in matched]
    if len(matched) == 1:
        return ids, os.path.join(directory, names[0]), names
    return ids, directory, names


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--listing", required=True, help="file of `<id>\\t<name>` lines")
    parser.add_argument("--dir", required=True, help="the report directory, e.g. .ci-report")
    parser.add_argument("--output", default=os.environ.get("GITHUB_OUTPUT"), help="default: $GITHUB_OUTPUT")
    args = parser.parse_args(argv)
    try:
        with open(args.listing, encoding="utf-8") as handle:
            artifacts = parse_listing(handle.read())
    except ValueError as err:
        print(f"::error::{err}", file=sys.stderr)
        return 1
    lines = []
    for key, prefix, folder in KINDS:
        ids, path, names = plan(artifacts, prefix, os.path.join(args.dir, folder))
        lines += [f"{key}-ids={ids}\n", f"{key}-path={path}\n", f"{key}-names<<{DELIMITER}\n"]
        lines += [f"{name}\n" for name in names] + [f"{DELIMITER}\n"]
    if args.output:
        with open(args.output, "a", encoding="utf-8") as handle:
            handle.writelines(lines)
    else:
        sys.stdout.writelines(lines)
    return 0


if __name__ == "__main__":
    sys.exit(main())
