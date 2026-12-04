"""Compute the next release version from commit messages since the latest vX.Y.Z tag."""

import argparse
import os
import re
import subprocess
import sys
import uuid
from dataclasses import dataclass
from typing import Literal

Version = tuple[int, int, int]

_TAG = re.compile(r"v([0-9]+)\.([0-9]+)\.([0-9]+)")
_SUBJECT = re.compile(r"^(?P<type>[A-Za-z]+)(\([^)]*\))?(?P<bang>!)?:")
_BREAKING_BODY = re.compile(r"^BREAKING CHANGE:", re.MULTILINE)


@dataclass
class Commit:
    sha: str
    subject: str
    body: str


def parse_tag(tag: str) -> Version | None:
    """Parse `vMAJOR.MINOR.PATCH`; anything else (pre-releases, build tags) is None."""
    m = _TAG.fullmatch(tag)
    if not m:
        return None
    return int(m[1]), int(m[2]), int(m[3])


def _kind(commit: Commit) -> Literal["major", "minor", "patch"]:
    m = _SUBJECT.match(commit.subject)
    if (m and m["bang"]) or _BREAKING_BODY.search(commit.body):
        return "major"
    if m and m["type"] == "feat":
        return "minor"
    return "patch"


def bump(commits: list[Commit]) -> Literal["major", "minor", "patch"]:
    kinds = {_kind(c) for c in commits}
    if "major" in kinds:
        return "major"
    if "minor" in kinds:
        return "minor"
    return "patch"


def next_version(latest: Version | None, commits: list[Commit], initial: Version) -> Version | None:
    if not commits:
        return None
    if latest is None:
        return initial
    major, minor, patch = latest
    kind = bump(commits)
    if kind == "major":
        return major + 1, 0, 0
    if kind == "minor":
        return major, minor + 1, 0
    return major, minor, patch + 1


NOTES_LIMIT = 200


def notes(commits: list[Commit], limit: int = NOTES_LIMIT) -> str:
    """Group commit subjects by kind; past `limit` commits keep the newest (git log lists them first)."""
    sections: dict[str, list[str]] = {
        "Breaking changes": [],
        "Features": [],
        "Fixes": [],
        "Other": [],
    }
    for c in commits[:limit]:
        m = _SUBJECT.match(c.subject)
        if _kind(c) == "major":
            title = "Breaking changes"
        elif m and m["type"] == "feat":
            title = "Features"
        elif m and m["type"] == "fix":
            title = "Fixes"
        else:
            title = "Other"
        sections[title].append(f"- {c.subject} ({c.sha[:7]})")
    text = "\n\n".join(f"### {t}\n" + "\n".join(lines) for t, lines in sections.items() if lines)
    if len(commits) > limit:
        text += f"\n\n… and {len(commits) - limit} more commits"
    return text


class GitError(Exception):
    """A git command failed; the message carries git's own stderr."""


def _git(*args: str) -> str:
    try:
        return subprocess.run(["git", *args], check=True, capture_output=True, text=True).stdout
    except subprocess.CalledProcessError as err:
        detail = (err.stderr or "").strip() or f"exit status {err.returncode}"
        raise GitError(f"git {' '.join(args)} failed: {detail}") from err


def _read_commits(latest_tag: str | None) -> list[Commit]:
    rev = "HEAD" if latest_tag is None else f"{latest_tag}..HEAD"
    raw = _git("log", rev, "--format=%H%x1f%s%x1f%b%x1e")
    commits = []
    for record in raw.split("\x1e"):
        if not record.strip():
            continue
        sha, subject, body = (record.strip("\n").split("\x1f") + ["", ""])[:3]
        commits.append(Commit(sha=sha.strip(), subject=subject, body=body.strip()))
    return commits


def _write_outputs(values: dict[str, str]) -> None:
    path = os.environ.get("GITHUB_OUTPUT")
    out = open(path, "a", encoding="utf-8") if path else sys.stdout  # noqa: SIM115
    try:
        for key, value in values.items():
            if "\n" in value or key == "notes":
                delim = f"EOF_{uuid.uuid4().hex}"
                out.write(f"{key}<<{delim}\n{value}\n{delim}\n")
            else:
                out.write(f"{key}={value}\n")
    finally:
        if path:
            out.close()


def main(argv: list[str] | None = None) -> int:
    try:
        return _main(argv)
    except GitError as err:
        print(f"::error::{err}", flush=True)
        return 1


def _main(argv: list[str] | None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--initial-version", default="0.1.0")
    args = parser.parse_args(argv)
    initial = parse_tag(f"v{args.initial_version}")
    if initial is None:
        parser.error("--initial-version must be MAJOR.MINOR.PATCH")

    if _git("rev-parse", "--is-shallow-repository").strip() == "true":
        print(
            "::error::Shallow clone: tags and history are incomplete. Check out with `fetch-depth: 0`.",
            flush=True,
        )
        return 1

    tagged = [(v, t) for t in _git("tag", "--merged", "HEAD").split() if (v := parse_tag(t))]
    latest, latest_tag = max(tagged, default=(None, None))
    commits = _read_commits(latest_tag)
    version = next_version(latest, commits, initial)
    if version is None:
        _write_outputs({"release": "false"})
        return 0
    text = ".".join(map(str, version))
    _write_outputs({"release": "true", "version": text, "tag": f"v{text}", "notes": notes(commits)})
    return 0


if __name__ == "__main__":
    sys.exit(main())
