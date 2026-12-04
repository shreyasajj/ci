"""Tidy and check the downloaded release artifacts: each must be in its own release-<name> folder.

actions/download-artifact extracts a lone artifact matching its pattern straight into the path and
several into <path>/<name>/. The release-artifacts action uploads a marker artifact first, so at
least two always match; this removes the marker and fails on anything not in a release-* folder.
With no release artifact at all the marker is the only match and its file lies in the path itself.

The run's artifact list can lag behind an upload: download-artifact then finds fewer artifacts, or
none, and does not fail. The marker is uploaded last, so a download without it is incomplete;
--has-marker tells the action to try again, and the final check fails without it.
"""

import argparse
import glob
import os
import shutil
import sys
from pathlib import Path

MARKER = "release-ci-layout-marker"
MARKER_FILE = "ci-release-layout-marker"
LAYOUT = "every release artifact must be in its own release-<name> folder"
INCOMPLETE = (
    f"the {MARKER} artifact uploaded just before the download was not downloaded: the run's artifact "
    "list was not up to date, so release artifacts may be missing"
)


def has_marker(directory: Path) -> bool:
    """Whether the download contains the marker, in its own folder or extracted flat."""
    return (directory / MARKER).is_dir() or (directory / MARKER_FILE).is_file()


def tidy(directory: Path) -> list[str]:
    """Remove the marker from directory; one error per entry that is not a release-* folder."""
    if not has_marker(directory):
        return [INCOMPLETE]
    if (directory / MARKER).is_dir():
        shutil.rmtree(directory / MARKER)
    if (directory / MARKER_FILE).is_file():
        (directory / MARKER_FILE).unlink()
    errors = []
    for entry in sorted(directory.iterdir()):
        if not entry.is_dir() or not entry.name.startswith("release-"):
            kind = "folder" if entry.is_dir() else "file"
            errors.append(f"unexpected {kind} {entry.name!r} in the downloaded release artifacts: {LAYOUT}")
    return errors


def files(directory: Path) -> list[str]:
    """The files the default `files` glob of publish-release (release/**/*) matches."""
    pattern = os.path.join(glob.escape(str(directory)), "**", "*")
    return sorted(
        path for path in glob.glob(pattern, recursive=True, include_hidden=True) if os.path.isfile(path)
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dir", required=True, type=Path, help="where the release artifacts were downloaded")
    parser.add_argument(
        "--has-marker", action="store_true", help="only check that the download is complete; change nothing"
    )
    args = parser.parse_args(argv)
    if args.has_marker:
        if has_marker(args.dir):
            return 0
        print(f"::warning::{INCOMPLETE}", file=sys.stderr)
        return 1
    errors = tidy(args.dir)
    for error in errors:
        print(f"::error::{error}", file=sys.stderr)
    if errors:
        return 1
    print("Release files (release/**/*):")
    for path in files(args.dir):
        print(path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
