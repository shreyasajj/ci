"""Plan the report's artifact downloads so every artifact lands in a folder named after it.

actions/download-artifact extracts the artifacts into <path>/<name>/ only when more than one
matches; a lone artifact is extracted straight into <path>. So the report lists the run's
artifacts itself and downloads them by id: several into <path> (one folder each), a single one
into <path>/<name>. The layout is then the same for one artifact and for many.

--listing holds one `<id>\\t<name>` line per artifact of the run (from the REST API). Like
download-artifact, only the newest artifact of each name counts (re-runs upload the name again).
"""

import argparse
import os
import sys

KINDS = (("tests", "ci-tests-", "tests"), ("coverage", "ci-coverage-", "coverage-in"))


def parse_listing(text: str) -> list[tuple[int, str]]:
    """The (id, name) pairs of the listing lines; blank lines are skipped."""
    artifacts = []
    for number, raw in enumerate(text.splitlines(), start=1):
        line = raw.strip()
        if not line:
            continue
        artifact_id, _, name = line.partition("\t")
        name = name.strip()
        if not artifact_id.isdigit() or not name or "/" in name or "\\" in name or name in (".", ".."):
            raise ValueError(f"artifact listing line {number} is not `<id><tab><name>`: {line!r}")
        artifacts.append((int(artifact_id), name))
    return artifacts


def latest(artifacts: list[tuple[int, str]]) -> dict[str, int]:
    """The newest (highest) id of each name."""
    newest: dict[str, int] = {}
    for artifact_id, name in artifacts:
        newest[name] = max(artifact_id, newest.get(name, artifact_id))
    return newest


def plan(artifacts: list[tuple[int, str]], prefix: str, directory: str) -> tuple[str, str]:
    """The comma separated ids to download and the download path, for names starting with prefix."""
    matched = sorted(
        (artifact_id, name) for name, artifact_id in latest(artifacts).items() if name.startswith(prefix)
    )
    ids = ",".join(str(artifact_id) for artifact_id, _ in matched)
    if len(matched) == 1:
        return ids, os.path.join(directory, matched[0][1])
    return ids, directory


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
        ids, path = plan(artifacts, prefix, os.path.join(args.dir, folder))
        lines += [f"{key}-ids={ids}\n", f"{key}-path={path}\n"]
    if args.output:
        with open(args.output, "a", encoding="utf-8") as handle:
            handle.writelines(lines)
    else:
        sys.stdout.writelines(lines)
    return 0


if __name__ == "__main__":
    sys.exit(main())
