"""Tidy and check the downloaded release artifacts: each must be in its own release-<name> folder.

actions/download-artifact extracts a lone artifact matching its pattern straight into the path and
several into <path>/<name>/. The release-artifacts action uploads a marker artifact first, so at
least two always match; this removes the marker and fails on anything not in a release-* folder.
With no release artifact at all the marker is the only match and its file lies in the path itself.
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


def tidy(directory: Path) -> list[str]:
    """Remove the marker from directory; one error per entry that is not a release-* folder."""
    if not directory.is_dir():
        return []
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
    args = parser.parse_args(argv)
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
