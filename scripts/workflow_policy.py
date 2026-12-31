"""Check a repository's workflows against the rules for its required report, releases and caches.

- A workflow with a job `report` has no path filter, because a workflow that does not start leaves
  the required check waiting. The report runs always and needs every job with tests; no job it needs,
  directly or through another, hides a failure (`continue-on-error`, `|| true`).
- Only the job `build`, or a workflow of the repository only `build` calls, uploads `release-*`. So
  may a job for another event than the one `publish` is for: it is never in a run that releases.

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
# Shared workflows with tests, and the action a hand-written job runs them with.
LANGUAGE = re.compile(r"shreyasajj/ci/\.github/workflows/(?:cpp|python|node|gradle)\.yml@")
TEST_LEVEL = re.compile(r"(?:^|/)actions/test-level(?:@|$)")
EXPRESSION = re.compile(r"\$\{\{.*?\}\}")
HIDDEN = re.compile(r"\|\|\s*(?:true|:)(?![\w./:-])")
PATHS = r"[\"']?paths(?:-ignore)?[\"']?\s*:"
EVENT = re.compile(r"github\.event_name == '(\w+)'")
# What makes a job run although one it needs was skipped, or a condition hard to read.
STATUS = re.compile(r"\b(?:always|cancelled|failure)\(\)")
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


def called(start: list[Job], jobs: dict[str, list[Job]]) -> list[Job]:
    """The jobs, and those of the repository's workflows they call."""
    waiting, found = list(start), []
    while waiting:
        job = waiting.pop(0)
        if any(job is other for other in found):
            continue
        found.append(job)
        if match := LOCAL.search(value(job.lines, "uses") or ""):
            waiting += jobs.get(match[1], [])
    return found


def release_jobs(jobs: dict[str, list[Job]]) -> list[Job]:
    """The jobs a release comes from, with those of the repository's workflows they call."""
    start = [
        job
        for file in jobs.values()
        for job in file
        if job.name in RELEASE_JOBS
        or any((name or "").startswith("release-") for _, name in artifacts(job, "upload-artifact"))
    ]
    return called(start, jobs)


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


def setting(job: Job, key: str) -> str:
    """The value of a key of the job itself, in one line."""
    indent = job.lines[0].indent if job.lines else 0
    found: list[str] = []
    for line in job.lines:
        if line.indent == indent and not line.text.startswith("- "):
            if found:
                break
            if line.text.startswith(f"{key}:"):
                found.append(line.text[len(key) + 1 :].strip())
        elif found:
            found.append(line.text)
    return " ".join(found)


def needs(job: Job) -> list[str]:
    return re.findall(r"[A-Za-z_][\w-]*", setting(job, "needs"))


def needed(job: Job, file: list[Job]) -> list[Job]:
    """The jobs of the file it waits for, directly or through others."""
    by_name = {other.name: other for other in file}
    found: dict[str, Job] = {}
    waiting = needs(job)
    while waiting:
        name = waiting.pop(0)
        if name in by_name and name not in found:
            found[name] = by_name[name]
            waiting += needs(by_name[name])
    return list(found.values())


def has_tests(job: Job, jobs: dict[str, list[Job]]) -> bool:
    return any(
        LANGUAGE.search(setting(each, "uses"))
        or any(
            TEST_LEVEL.search((value(step, "uses") or "").split(" ")[0].strip("\"'")) for step in steps(each)
        )
        for each in called([job], jobs)
    )


def path_filters(on: list[Line]) -> list[Line]:
    """The lines of the trigger that filter by path; an input may be named `paths` too."""
    found = []
    event = None
    for line in on:
        if event is None or line.indent <= event.indent:
            event = line
            if re.search(rf"[{{,]\s*{PATHS}", line.text):
                found.append(line)
            if line.indent == 0:
                event = None
        elif re.match(PATHS, line.text) and re.match(r"[\"']?(?:push|pull_request)\b", event.text):
            found.append(line)
    return found


def check_report(name: str, on: list[Line], jobs: dict[str, list[Job]]) -> list[str]:
    """The rules of a workflow file that has the job `report`."""
    file = jobs[name]
    report = next((job for job in file if job.name == "report"), None)
    if report is None:
        return []
    problems = [
        f"{name}:{line.number}: a path filter on the workflow of the required report, "
        "which then never comes for other files"
        for line in path_filters(on)
    ]
    where = f"{name}:{report.number}: the report"
    condition = setting(report, "if").strip("\"'").lstrip(">|-").strip()
    if condition.removeprefix("${{").removesuffix("}}").strip() != "always()":
        problems.append(f"{where} needs `if: always()` and nothing else, so that it cannot be skipped")
    own = needs(report)
    for job in file:
        later = any(other is report for other in needed(job, file))
        if job is not report and job.name not in own and not later and has_tests(job, jobs):
            problems.append(f"{where} does not need {job.name}, whose tests would not count")
    for job in called(needed(report, file), jobs):
        for line in job.lines:
            at = f"{job.file}:{line.number}: job {job.name}, which the report needs,"
            key, _, after = line.text.removeprefix("- ").partition(":")
            if key == "continue-on-error" and after.strip() not in OFF:
                problems.append(f"{at} has continue-on-error")
            elif HIDDEN.search(EXPRESSION.sub("", line.text)):
                problems.append(f"{at} hides a failure: {line.text}")
    return problems


def from_build(job: Job, jobs: dict[str, list[Job]], seen: tuple[str, ...] = ()) -> bool:
    """Whether the job is `build`, or only `build` calls its workflow."""
    if job.name == "build":
        return True
    callers = [
        other
        for file in jobs.values()
        for other in file
        if (match := LOCAL.search(setting(other, "uses"))) and match[1] == job.file
    ]
    return (
        bool(callers)
        and job.file not in seen
        and all(from_build(other, jobs, (*seen, job.file)) for other in callers)
    )


def only_event(job: Job) -> str | None:
    """The event the job's `if:` limits it to."""
    condition = setting(job, "if")
    if "||" in condition or re.search(r"!\s*\(", condition):
        return None
    terms = condition.removeprefix("${{").removesuffix("}}").split("&&")
    return next((match[1] for term in terms if (match := EVENT.fullmatch(term.strip()))), None)


def release_event(job: Job, file: list[Job]) -> str | None:
    """The event the job is limited to, by itself or by a job whose skipping skips it too."""
    if (event := only_event(job)) or STATUS.search(setting(job, "if")):
        return event
    before = [other for other in file if other.name in needs(job)]
    return next((event for other in before if (event := release_event(other, file))), None)


def never_released(job: Job, file: list[Job]) -> bool:
    """Whether no run has both this job and the file's `publish`."""
    event = only_event(job)
    publish = next((release_event(other, file) for other in file if other.name == "publish"), None)
    return event is not None and publish is not None and event != publish


def check_release_uploads(job: Job, jobs: dict[str, list[Job]]) -> list[str]:
    """`release-*` from another job than `build`; also a name given to a workflow of the repository."""
    names = artifacts(job, "upload-artifact")
    if LOCAL.search(setting(job, "uses")):
        given = [line for line in job.lines if re.match(r"[\w-]*artifact:", line.text)]
        names += [(line.number, line.text.partition(":")[2].strip().strip("\"'")) for line in given]
    return [
        f"{job.file}:{number}: job {job.name} uploads {name}: what is released comes from the job build"
        for number, name in names
        if (name or "").startswith("release-")
        and not from_build(job, jobs)
        and not never_released(job, jobs[job.file])
    ]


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
    for name in jobs:
        problems += check_report(name, section(read_lines(files[name]), "on"), jobs)
    for file in jobs.values():
        problems += [problem for job in file for problem in check_release_uploads(job, jobs)]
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
    print(f"{len(paths)} workflows, {len(problems)} violations")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
