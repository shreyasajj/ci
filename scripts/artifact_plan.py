"""Plan the report's artifact downloads so every artifact lands in a folder named after it.

actions/download-artifact extracts the artifacts into <path>/<name>/ only when more than one
matches; a lone artifact is extracted straight into <path>. So the report lists the run's
artifacts itself and downloads them by id: several into <path> (one folder each), a single one
into <path>/<name>. The layout is then the same for one artifact and for many.

--listing holds one `<id>\\t<name>\\t<created_at>\\t<expired>` line per artifact of the run, from
the REST API, which lists the artifacts of every attempt of the run. A re-run uploads a name again,
and only the artifact of the latest attempt that made it counts: with "Re-run failed jobs" the
re-run jobs' artifacts come from the new attempt and the others' from the earlier one. The API
gives no attempt number, and artifact ids do not grow with time (a re-run's artifact can have a
lower id than the one it replaces), so the newest `created_at` wins and the higher id only breaks
a tie. When the winner has expired, the name is left out (an older attempt's artifact is not used
instead), so the report says its results are missing. Artifacts of other kinds are skipped before
their names are checked, so an unrelated artifact can never fail the report. The planned names go
to `<kind>-names`, so the report can check that each one's folder is there after the download
(download-artifact only warns about a missing id).
"""

import argparse
import os
import sys
from datetime import UTC, datetime
from typing import NamedTuple

KINDS = (("tests", "ci-tests-", "tests"), ("coverage", "ci-coverage-", "coverage-in"))
PREFIXES = tuple(prefix for _, prefix, _ in KINDS)
DELIMITER = "CI_ARTIFACT_NAMES"
FORMAT = "`<id><tab><name><tab><created_at><tab><expired>`"
# An artifact the API gives no creation time loses to every artifact of its name that has one.
NO_TIME = datetime.min.replace(tzinfo=UTC)


class Artifact(NamedTuple):
    id: int
    name: str
    created: datetime
    expired: bool


def _created(value: str, number: int) -> datetime:
    if value in ("", "null"):
        return NO_TIME
    try:
        created = datetime.fromisoformat(value)
    except ValueError:
        created = None
    if created is None or created.tzinfo is None:
        raise ValueError(f"artifact listing line {number}: {value!r} is not a time with a time zone")
    return created


def parse_listing(text: str) -> list[Artifact]:
    """The artifacts of the listing lines of the report's kinds; other lines are skipped."""
    artifacts = []
    for number, raw in enumerate(text.splitlines(), start=1):
        line = raw.strip(" \r")
        if not line:
            continue
        fields = line.split("\t")
        if len(fields) != 4 or not fields[0].isdigit() or fields[3] not in ("true", "false"):
            raise ValueError(f"artifact listing line {number} is not {FORMAT}: {line!r}")
        artifact_id, name, created, expired = fields
        name = name.strip()
        if not name.startswith(PREFIXES):
            continue
        if any(char in name for char in "/\\"):
            raise ValueError(f"artifact listing line {number}: {name!r} cannot be a folder name")
        artifacts.append(Artifact(int(artifact_id), name, _created(created, number), expired == "true"))
    return artifacts


def latest(artifacts: list[Artifact]) -> dict[str, Artifact]:
    """The artifact of each name from the latest attempt: the newest created_at, then the highest id."""
    newest: dict[str, Artifact] = {}
    for artifact in artifacts:
        current = newest.get(artifact.name)
        if current is None or (artifact.created, artifact.id) > (current.created, current.id):
            newest[artifact.name] = artifact
    return newest


def plan(artifacts: list[Artifact], prefix: str, directory: str) -> tuple[str, str, list[str]]:
    """The comma separated ids to download, the download path and the names, for names with prefix."""
    matched = sorted(
        (artifact.id, name)
        for name, artifact in latest(artifacts).items()
        if name.startswith(prefix) and not artifact.expired
    )
    ids = ",".join(str(artifact_id) for artifact_id, _ in matched)
    names = [name for _, name in matched]
    if len(matched) == 1:
        return ids, os.path.join(directory, names[0]), names
    return ids, directory, names


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--listing", required=True, help="file of " + FORMAT.replace("`", "") + " lines")
    parser.add_argument("--dir", required=True, help="the report directory, e.g. .ci-report")
    parser.add_argument("--output", default=os.environ.get("GITHUB_OUTPUT"), help="default: $GITHUB_OUTPUT")
    args = parser.parse_args(argv)
    try:
        with open(args.listing, encoding="utf-8") as handle:
            artifacts = parse_listing(handle.read())
    except ValueError as err:
        print(f"::error::{err}", file=sys.stderr)
        return 1
    for name, artifact in sorted(latest(artifacts).items()):
        if artifact.expired:
            print(
                f"::warning::The latest {name} artifact (id {artifact.id}) has expired; it is not used.",
                file=sys.stderr,
            )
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
