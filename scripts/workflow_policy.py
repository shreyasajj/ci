"""Check a repository's workflows against the rules that keep caches out of its releases.

- A release job (build, package, publish, one that uploads a `release-*` artifact, and every job of
  a workflow of the repository such a job calls) uses no cache and no compiler cache, and downloads
  only artifacts a release job of the same workflow file uploaded.
- Only the default branch writes caches: no `actions/cache` and no `cache:` of a setup action (both
  save on every ref), `actions/cache/save` only behind an `if:` on the default branch, and
  `cache-save` only `default-branch` or `never`.
- No `pull_request_target` or `workflow_run` trigger: they run on the default branch for a pull
  request, so its code could write a cache that a trusted run restores.

The files are read as text, without a YAML library. What cannot be read fails the check.
"""

import argparse
import re
import sys
from pathlib import Path
from typing import NamedTuple

RELEASE_JOBS = ("build", "package", "publish")
OFF = ("", '""', "''", "false", '"false"', "'false'")
CACHE_ACTION = re.compile(
    r"actions/cache(?:/restore|/save)?@|shreyasajj/ci/actions/(?:cache-\w+|compiler-cache|level-image)@"
)
CACHE_INPUTS = (
    "cache",
    "cache-paths",
    "compiler-cache",
    "pip-cache",
    "cache-from",
    "cache-to",
    "image-context",
)
LAUNCHER = re.compile(r"COMPILER_LAUNCHER|\bs?ccache\b")
LOCAL = re.compile(r"\./\.github/workflows/([\w.-]+)")
ON_DEFAULT_BRANCH = re.compile(r"default_branch|refs/heads/(?:main|master)\b")
UNTRUSTED = re.compile(r"\b(pull_request_target|workflow_run)\b")


class Line(NamedTuple):
    number: int
    indent: int
    text: str


class Job(NamedTuple):
    file: str
    name: str
    number: int
    lines: list[Line]


def read_lines(text: str) -> list[Line]:
    """The lines with something on them, without comment lines and trailing comments."""
    lines = []
    for number, raw in enumerate(text.splitlines(), start=1):
        stripped = re.sub(r"(?:^|\s)#.*$", "", raw).rstrip()
        if stripped:
            lines.append(Line(number, len(stripped) - len(stripped.lstrip()), stripped.lstrip()))
    return lines


def section(lines: list[Line], key: str) -> list[Line]:
    """The lines of a top-level key, its own first."""
    names = (f"{key}:", f'"{key}":', f"'{key}':")
    start = next(
        (n for n, line in enumerate(lines) if line.indent == 0 and line.text.startswith(names)), None
    )
    if start is None:
        return []
    end = next((n for n in range(start + 1, len(lines)) if lines[n].indent == 0), len(lines))
    return lines[start:end]


def read_jobs(file: str, text: str) -> list[Job]:
    lines = section(read_lines(text), "jobs")
    if len(lines) < 2 or lines[0].text != "jobs:":
        raise ValueError(f"{file}: the jobs cannot be read")
    indent = lines[1].indent
    found: list[Job] = []
    for line in lines[1:]:
        if line.indent > indent:
            found[-1].lines.append(line)
            continue
        match = re.fullmatch(r"([\w-]+):(?: &[\w-]+)?", line.text)
        if line.indent < indent or not match:
            raise ValueError(f"{file}:{line.number}: this job cannot be read: {line.text}")
        found.append(Job(file, match[1], line.number, []))
    return found


def steps(job: Job) -> list[list[Line]]:
    """The lines of each step; a step starts with the `- ` of the list below `steps:`."""
    start = next((n for n, line in enumerate(job.lines) if line.text == "steps:"), None)
    if start is None or start + 1 == len(job.lines):
        return []
    indent = job.lines[start + 1].indent
    found: list[list[Line]] = []
    for line in job.lines[start + 1 :]:
        if line.indent == indent and line.text.startswith("- "):
            found.append([Line(line.number, indent + 2, line.text[2:].lstrip())])
        elif line.indent <= indent:
            break  # the next key of the job
        else:
            found[-1].append(line)
    return found


def value(lines: list[Line], key: str) -> str | None:
    """The text after the first `key:`; a block's is its first character."""
    return next(
        (line.text[len(key) + 1 :].strip() for line in lines if line.text.startswith(f"{key}:")), None
    )


def with_name(step: list[Line]) -> str | None:
    """The `name` input of the step's action, not the name of the step."""
    start = next((n for n, line in enumerate(step) if line.text == "with:"), None)
    if start is None:
        return None
    name = value([line for line in step[start + 1 :] if line.indent > step[start].indent], "name")
    return name.strip("\"'") if name else None


def artifacts(job: Job, action: str) -> list[tuple[int, str | None]]:
    """The line and artifact name of each step with actions/<action>."""
    return [
        (step[0].number, with_name(step))
        for step in steps(job)
        if (value(step, "uses") or "").strip("\"'").startswith(f"actions/{action}@")
    ]


def release_jobs(jobs: dict[str, list[Job]]) -> list[Job]:
    """The jobs a release comes from, with those of the repository's workflows they call."""
    waiting = [
        job
        for file in jobs.values()
        for job in file
        if job.name in RELEASE_JOBS
        or any((name or "").startswith("release-") for _, name in artifacts(job, "upload-artifact"))
    ]
    found: list[Job] = []
    while waiting:
        job = waiting.pop(0)
        if any(job is other for other in found):
            continue
        found.append(job)
        if match := LOCAL.search(value(job.lines, "uses") or ""):
            waiting += jobs.get(match[1], [])
    return found


def check_release_job(job: Job, own: set[str | None]) -> list[str]:
    where = f"release job {job.name}"
    problems = []
    for line in job.lines:
        key, _, setting = line.text.removeprefix("- ").partition(":")
        cached = CACHE_ACTION.search(line.text) or (key in CACHE_INPUTS and setting.strip() not in OFF)
        if cached:
            problems.append(f"{job.file}:{line.number}: {where} uses a cache: {line.text}")
        elif LAUNCHER.search(line.text):
            problems.append(f"{job.file}:{line.number}: {where} uses a compiler cache: {line.text}")
        elif key == "download-artifacts" and setting.strip() not in OFF:
            problems.append(f"{job.file}:{line.number}: {where} downloads artifacts of other jobs")
    for number, name in artifacts(job, "download-artifact"):
        if name is None or name not in own:
            problems.append(
                f"{job.file}:{number}: {where} downloads {name or 'artifacts without naming one'}, "
                "which no release job of this file uploads"
            )
    return problems


def check_writes(job: Job) -> list[str]:
    problems = []
    shared_cache = any("shreyasajj/ci/actions/" in (value(step, "uses") or "") for step in steps(job))
    for step in steps(job):
        uses = (value(step, "uses") or "").strip("\"'")
        where = f"{job.file}:{step[0].number}: job {job.name}"
        if uses.startswith("actions/cache@"):
            problems.append(f"{where}: actions/cache saves on every ref; use actions/cache/restore")
        if uses.startswith("actions/cache/save@"):
            condition = " ".join(line.text for line in step if line.text.startswith("if:"))
            if not ON_DEFAULT_BRANCH.search(condition):
                problems.append(f"{where}: actions/cache/save needs an `if:` on the default branch")
        if uses.startswith("actions/setup-") and (value(step, "cache") or "") not in OFF:
            problems.append(f"{where}: the cache of {uses.partition('@')[0]} is saved on every ref")
    for line in job.lines:
        key, _, setting = line.text.partition(":")
        if key == "cache-save" or (key == "save" and shared_cache):
            policy = setting.strip().strip("\"'")
            if policy not in ("default-branch", "never"):
                problems.append(f"{job.file}:{line.number}: {key} is {policy!r}: use default-branch or never")
    return problems


def check(files: dict[str, str]) -> list[str]:
    """The violations in the workflow files, given by name."""
    problems = []
    jobs: dict[str, list[Job]] = {}
    for name, text in files.items():
        for line in section(read_lines(text), "on"):
            if match := UNTRUSTED.search(line.text):
                problems.append(
                    f"{name}:{line.number}: {match[1]} runs on the default branch for a pull request"
                )
        try:
            jobs[name] = read_jobs(name, text)
        except ValueError as error:
            problems.append(str(error))
    release = release_jobs(jobs)
    for job in release:
        same_file = [other for other in release if other.file == job.file]
        own = {name for other in same_file for _, name in artifacts(other, "upload-artifact")}
        problems += check_release_job(job, own)
    problems += [problem for file in jobs.values() for job in file for problem in check_writes(job)]
    return problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("directory", type=Path, help="the workflows, such as .github/workflows")
    directory = parser.parse_args(argv).directory
    paths = sorted(path for path in directory.glob("*") if path.suffix in (".yml", ".yaml"))
    if not paths:
        print(f"::error::no workflow in {directory}", file=sys.stderr)
        return 1
    problems = check({path.name: path.read_text(encoding="utf-8") for path in paths})
    for problem in problems:
        print(f"::error::{problem}", file=sys.stderr)
    print(f"{len(paths)} workflows, {len(problems)} violations of the cache and release rules")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
