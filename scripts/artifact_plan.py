"""Pick the report's artifacts of the run and download each into a folder named after it.

--listing holds one `<id>\\t<name>\\t<created_at>\\t<expired>\\t<digest>` line per artifact of the
run, from the REST API, which lists the artifacts of every attempt of the run. A re-run uploads a
name again, and only the artifact of the latest attempt that made it counts: with "Re-run failed
jobs" the re-run jobs' artifacts come from the new attempt and the others' from the earlier one.
The API gives no attempt number, and artifact ids do not grow with time (a re-run's artifact often
has a lower id than the one it replaces), so the newest `created_at` wins and the higher id only
breaks a tie. When the winner has expired, the name is left out (an older attempt's artifact is
not used instead), so the report says its results are missing.

actions/download-artifact cannot download these: even by id it keeps only the highest id of each
name, so it drops a re-run's artifact with a lower id. With --download each artifact is fetched
through the REST API (`gh api`), checked against the digest of the listing and extracted into
<dir>/<folder>/<name>/. The API sometimes answers a 5xx for an artifact that is there, so a failed
`gh api` is tried again after RETRY_DELAYS; a download that still fails is reported and its folder
left missing.

Artifacts of other kinds are skipped before their names are checked, so an unrelated artifact can
never fail the report. The picked names go to `<kind>-names`, so the report can check that each
one's folder is there after the download.
"""

import argparse
import hashlib
import os
import subprocess
import sys
import tempfile
import time
import zipfile
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import PurePosixPath
from typing import NamedTuple

KINDS = (("tests", "ci-tests-", "tests"), ("coverage", "ci-coverage-", "coverage-in"))
PREFIXES = tuple(prefix for _, prefix, _ in KINDS)
DELIMITER = "CI_ARTIFACT_NAMES"
FORMAT = "`<id><tab><name><tab><created_at><tab><expired><tab><digest>`"
# An artifact the API gives no creation time loses to every artifact of its name that has one.
NO_TIME = datetime.min.replace(tzinfo=UTC)
# Seconds to wait before each further try of a failed `gh api` download.
RETRY_DELAYS = (2, 5, 10)


class Artifact(NamedTuple):
    id: int
    name: str
    created: datetime
    expired: bool
    digest: str = ""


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
        if len(fields) != 5 or not fields[0].isdigit() or fields[3] not in ("true", "false"):
            raise ValueError(f"artifact listing line {number} is not {FORMAT}: {line!r}")
        artifact_id, name, created, expired, digest = fields
        name = name.strip()
        if not name.startswith(PREFIXES):
            continue
        if any(char in name for char in "/\\") or name in (".", ".."):
            raise ValueError(f"artifact listing line {number}: {name!r} cannot be a folder name")
        digest = "" if digest == "null" else digest
        artifacts.append(
            Artifact(int(artifact_id), name, _created(created, number), expired == "true", digest)
        )
    return artifacts


def latest(artifacts: list[Artifact]) -> dict[str, Artifact]:
    """The artifact of each name from the latest attempt: the newest created_at, then the highest id."""
    newest: dict[str, Artifact] = {}
    for artifact in artifacts:
        current = newest.get(artifact.name)
        if current is None or (artifact.created, artifact.id) > (current.created, current.id):
            newest[artifact.name] = artifact
    return newest


def plan(artifacts: list[Artifact], prefix: str) -> list[Artifact]:
    """The artifacts to download for names with prefix, by id."""
    picked = latest(artifacts).values()
    return sorted(
        (artifact for artifact in picked if artifact.name.startswith(prefix) and not artifact.expired),
        key=lambda artifact: artifact.id,
    )


Runner = Callable[..., subprocess.CompletedProcess]
Sleeper = Callable[[float], None]


def _fetch(command: list[str], archive: str, run: Runner, sleep: Sleeper) -> bool:
    """Run `gh api` into archive, trying again after each of RETRY_DELAYS; whether it succeeded."""
    for delay in (*RETRY_DELAYS, None):
        with open(archive, "wb") as handle:
            if run(command, stdout=handle, check=False).returncode == 0:
                return True
        if delay is not None:
            print(f"::warning::{' '.join(command)} failed; trying again in {delay}s", file=sys.stderr)
            sleep(delay)
    return False


def download(
    repository: str,
    artifact: Artifact,
    directory: str,
    run: Runner = subprocess.run,
    sleep: Sleeper = time.sleep,
) -> str:
    """Download and extract the artifact into directory/<name>/; the error, or "" on success."""
    what = f"artifact {artifact.name!r} (id {artifact.id})"
    with tempfile.TemporaryDirectory() as temp:
        archive = os.path.join(temp, "artifact.zip")
        url = f"repos/{repository}/actions/artifacts/{artifact.id}/zip"
        if not _fetch(["gh", "api", url], archive, run, sleep):
            return f"could not download {what}"
        with open(archive, "rb") as handle:
            digest = "sha256:" + hashlib.file_digest(handle, "sha256").hexdigest()
        if artifact.digest and digest != artifact.digest:
            return f"{what} has digest {digest}, the run lists {artifact.digest}"
        try:
            with zipfile.ZipFile(archive) as archived:
                for member in archived.namelist():
                    parts = PurePosixPath(member.replace("\\", "/")).parts
                    if member.startswith(("/", "\\")) or ".." in parts or ":" in member:
                        return f"{what} holds {member!r}, a path outside its folder"
                archived.extractall(os.path.join(directory, artifact.name))
        except zipfile.BadZipFile:
            return f"{what} is not a zip archive"
    return ""


def main(argv: list[str] | None = None, run: Runner = subprocess.run, sleep: Sleeper = time.sleep) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--listing", required=True, help="file of " + FORMAT.replace("`", "") + " lines")
    parser.add_argument("--dir", required=True, help="the report directory, e.g. .ci-report")
    parser.add_argument("--download", metavar="OWNER/REPO", help="download the picked artifacts of this run")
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
        picked = plan(artifacts, prefix)
        lines += [f"{key}-names<<{DELIMITER}\n"] + [f"{a.name}\n" for a in picked] + [f"{DELIMITER}\n"]
        for artifact in picked:
            print(f"{artifact.name}: id {artifact.id}, created {artifact.created.isoformat()}")
            error = args.download and download(
                args.download, artifact, os.path.join(args.dir, folder), run, sleep
            )
            if error:
                print(f"::error::{error}", file=sys.stderr)
    if args.output:
        with open(args.output, "a", encoding="utf-8") as handle:
            handle.writelines(lines)
    else:
        sys.stdout.writelines(lines)
    return 0


if __name__ == "__main__":
    sys.exit(main())
