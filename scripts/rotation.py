"""Take turns testing on many platforms, a few each night, and remember when each was last tested.

select: the targets to test now. First those that have not passed for `max_age_days`, then those that
never ran, then the most overdue for their `interval_days`; never more than --max-legs.
record: add this run's results to the state, list every target, and fail when one has not passed for
more than its `max_age_days`, so that no target stops being tested unnoticed.
check: play the calendar with every test passing; fails when --max-legs is not enough.

The state is the artifact `rotation-state` of the workflow's own runs, because the workflow may not
write to the repository. Only a scheduled or manual run of this workflow on the default branch is
believed: a pull request can upload an artifact of that name too. Without a state, the test results
of the recent runs stand in, and a target they do not show counts as never run.
"""

import argparse
import json
import os
import subprocess
import sys
import tempfile
import time
import xml.etree.ElementTree as ET
from collections.abc import Iterator, Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import NamedTuple

from annotations import escape_data
from artifact_plan import Artifact, Runner, Sleeper, download, fetch, latest
from junit import load_level
from markdown import cell
from platform_targets import Leg, Target, TargetError, outputs, parse_targets, result_name, write_outputs

SCHEMA = 1
STATE = "rotation-state"
FILE = f"{STATE}.json"
EVENTS = ("schedule", "workflow_dispatch")
RESULT_NAME = "ci-tests-integration-platform-{id}-integration"
# test-level keeps its results for 7 days.
RESULT_DAYS = 8
MAX_LEGS = 12
MAX_VERSIONS = 300
DASH = "–"


class Unavailable(Exception):
    """GitHub did not answer; not the same as an answer that there is nothing."""


class Result(NamedTuple):
    date: datetime
    run: int
    attempt: int
    result: str
    method: str
    versions: str


class Entry(NamedTuple):
    first_seen: datetime
    last_run: Result | None
    last_success: Result | None


State = dict[str, Entry]


# Selection


def _limits(target: Target) -> tuple[int, int]:
    """The interval and the maximum age of a target that runs."""
    if target.interval_days is None or target.max_age_days is None:
        raise TargetError(f"target {target.id} needs interval_days and max_age_days")
    if target.interval_days > target.max_age_days:
        raise TargetError(f"target {target.id}: interval_days is longer than max_age_days")
    return target.interval_days, target.max_age_days


def _days(since: datetime, now: datetime) -> int:
    """Nights between two times: a run some minutes earlier than yesterday's is still a day later."""
    return (now.date() - since.date()).days


def _age(entry: Entry, now: datetime) -> int:
    """Days without a success."""
    return _days(entry.last_success.date if entry.last_success else entry.first_seen, now)


def choose(targets: Mapping[str, Target], state: State, now: datetime, budget: int) -> list[Leg]:
    ranked = []
    for target in targets.values():
        if not target.runnable:
            continue
        interval, most = _limits(target)
        entry = state.get(target.id, Entry(now, None, None))
        age = _age(entry, now)
        since = _days(entry.last_run.date, now) if entry.last_run else 0
        if age >= most:
            rank, reason = (0, -age / most), f"no success for {age} days, the most is {most}"
        elif entry.last_run is None:
            rank, reason = (1, 0.0), "never run"
        elif since >= interval:
            rank, reason = (2, -since / interval), f"last run {since} days ago, every {interval}"
        else:
            continue
        ranked.append((rank, target.id, Leg(target, (), reason)))
    return [leg for _, _, leg in sorted(ranked, key=lambda entry: entry[:2])[:budget]]


def late(targets: Mapping[str, Target], state: State, now: datetime) -> list[str]:
    """The targets that have not passed for more than their maximum age."""
    return [
        target.id
        for target in targets.values()
        if target.runnable and target.id in state and _age(state[target.id], now) > _limits(target)[1]
    ]


def simulate(targets: Mapping[str, Target], budget: int) -> list[str]:
    """The targets that get too old though every test passes, with one run a night from an empty state."""
    runnable = {target.id: target for target in targets.values() if target.runnable}
    nights = 3 * max((_limits(target)[1] for target in runnable.values()), default=0)
    now = start = datetime(2000, 1, 1, tzinfo=UTC)
    state = {name: Entry(start, None, None) for name in runnable}
    found: set[str] = set()
    for night in range(nights + 1):
        now = start + timedelta(days=night)
        # Before the night's tests, which would hide that a target had to wait for too long.
        found.update(late(runnable, state, now))
        passed = Result(now, 0, 0, "success", "", "")
        legs = choose(runnable, state, now, budget)
        state = update(state, {leg.target.id: passed for leg in legs}, now)
    return [name for name in runnable if name in found]


# The state


def _result(data: object) -> Result | None:
    if data is None:
        return None
    if not isinstance(data, dict) or set(data) != set(Result._fields):
        raise ValueError("a result of the state has other fields")
    found = Result(**data | {"date": _time(data["date"])})
    numbers, texts = (found.run, found.attempt), (found.result, found.method, found.versions)
    if not all(type(value) is int for value in numbers) or not all(isinstance(text, str) for text in texts):
        raise ValueError("a result of the state has a wrong value")
    return found


def _time(value: object) -> datetime:
    found = datetime.fromisoformat(value) if isinstance(value, str) else None
    if found is None or found.tzinfo is None:
        raise ValueError(f"{value!r} is not a time with a time zone")
    return found


def parse_state(text: str) -> State:
    data = json.loads(text)
    if (
        not isinstance(data, dict)
        or data.get("schema") != SCHEMA
        or not isinstance(data.get("targets"), dict)
    ):
        raise ValueError(f"the state is not an object with schema {SCHEMA} and targets")
    state = {}
    for name, entry in data["targets"].items():
        if not isinstance(entry, dict) or set(entry) != set(Entry._fields):
            raise ValueError(f"the state of {name!r} has other fields")
        state[name] = Entry(
            _time(entry["first_seen"]), _result(entry["last_run"]), _result(entry["last_success"])
        )
    return state


def write_state(state: State) -> str:
    def fields(result: Result | None) -> dict | None:
        return result and result._asdict() | {"date": result.date.isoformat()}

    entries = {
        name: {
            "first_seen": entry.first_seen.isoformat(),
            "last_run": fields(entry.last_run),
            "last_success": fields(entry.last_success),
        }
        for name, entry in state.items()
    }
    return json.dumps({"schema": SCHEMA, "targets": entries}, indent=1) + "\n"


def update(state: State, results: Mapping[str, Result], now: datetime) -> State:
    """The state with the results that are newer than what it has."""
    after = dict(state)
    for name, result in results.items():
        entry = after.get(name, Entry(now, None, None))
        if entry.last_run is None or result.date >= entry.last_run.date:
            entry = entry._replace(last_run=result)
        if result.result == "success" and (
            entry.last_success is None or result.date >= entry.last_success.date
        ):
            entry = entry._replace(last_success=result)
        after[name] = entry
    return after


# GitHub


def accepts(run: Mapping, repository: str, workflow: str, branch: str) -> bool:
    """Whether a run is the workflow's own on the default branch of the repository."""
    return (
        str(run.get("path")).partition("@")[0] == workflow
        and run.get("head_branch") == branch
        and run.get("event") in EVENTS
        and all(
            (run.get(key) or {}).get("full_name") == repository for key in ("repository", "head_repository")
        )
    )


class GitHub:
    """The questions to the REST API, through `gh api`."""

    def __init__(self, repository: str, workflow: str, run: Runner, sleep: Sleeper):
        self.repository, self.workflow = repository, workflow
        self._run, self._sleep = run, sleep

    def _get(self, path: str, *options: str) -> list[dict]:
        """The objects of the answer, one per line."""
        command = ["gh", "api", f"repos/{self.repository}{path}", *options]
        with tempfile.TemporaryDirectory() as temp:
            answer = Path(temp) / "answer"
            if not fetch(command, str(answer), self._run, self._sleep):
                raise Unavailable(f"GitHub did not answer {command[2]}")
            return [json.loads(line) for line in answer.read_text("utf-8").splitlines()]

    def _artifacts(self, path: str) -> list[dict]:
        return self._get(path, "--paginate", "--jq", ".artifacts[] | tojson")

    def files(self, artifact: dict, directory: str) -> Path:
        """The folder with the files of an artifact."""
        picked = _artifact(artifact)
        if error := download(self.repository, picked, directory, self._run, self._sleep):
            raise Unavailable(error)
        return Path(directory) / picked.name

    def run_artifacts(self, run: int) -> list[dict]:
        """The artifacts of a run by name, each from the latest attempt that has it."""
        found = {
            entry["id"]: entry for entry in self._artifacts(f"/actions/runs/{run}/artifacts?per_page=100")
        }
        newest = latest([_artifact(entry) for entry in found.values()])
        return [found[artifact.id] for artifact in newest.values() if not artifact.expired]

    def states(self) -> Iterator[dict]:
        """The state artifacts that can be believed, the newest first."""
        about = self._get("", "--jq", "{id, default_branch} | tojson")[0]
        found = self._artifacts(f"/actions/artifacts?name={STATE}&per_page=100")
        for artifact in sorted(found, key=lambda entry: _time(entry["created_at"]), reverse=True):
            origin = artifact.get("workflow_run") or {}
            # What the listing shows saves the question for the run.
            if (
                not artifact["expired"]
                and origin.get("head_branch") == about["default_branch"]
                and origin.get("repository_id") == origin.get("head_repository_id") == about["id"]
                and self._accepted(self._get(f"/actions/runs/{origin['id']}", "--jq", "tojson")[0], about)
            ):
                yield artifact

    def _accepted(self, run: dict, about: dict) -> bool:
        return accepts(run, self.repository, self.workflow, about["default_branch"])

    def recent_runs(self, now: datetime) -> list[dict]:
        """The workflow's runs whose test results can still be there, the oldest first."""
        about = self._get("", "--jq", "{id, default_branch} | tojson")[0]
        since = (now - timedelta(days=RESULT_DAYS)).date().isoformat()
        runs = []
        for event in EVENTS:
            query = f"event={event}&branch={about['default_branch']}&created=%3E%3D{since}&per_page=100"
            runs += self._get(f"/actions/runs?{query}", "--paginate", "--jq", ".workflow_runs[] | tojson")
        return sorted(
            (run for run in runs if self._accepted(run, about)), key=lambda run: _time(run["created_at"])
        )


def _artifact(entry: dict) -> Artifact:
    created = _time(entry["created_at"])
    return Artifact(entry["id"], entry["name"], created, entry["expired"], entry.get("digest") or "")


def _versions(directory: Path) -> str:
    """The property `versions` of the test results, where a leg can say what it tested."""
    for file in sorted(directory.glob("*.xml")):
        try:
            root = ET.parse(file).getroot()
        except ET.ParseError:
            continue
        for entry in root.iter("property"):
            if entry.get("name") == "versions":
                return " ".join((entry.get("value") or "").split())[:MAX_VERSIONS]
    return ""


def read_results(
    github: GitHub, run: int, attempt: int, targets: Mapping[str, Target], pattern: str
) -> dict[str, Result]:
    """What the legs of a run left, by target."""
    names = {result_name(pattern, name): target for name, target in targets.items()}
    results = {}
    for artifact in github.run_artifacts(run):
        target = names.get(artifact["name"])
        if target is None:
            continue
        with tempfile.TemporaryDirectory() as temp:
            folder = github.files(artifact, temp)
            level = load_level(pattern.split("-")[2], [folder], strict=True)
            passed = level.ok and level.passed_total > 0
            results[target.id] = Result(
                _time(artifact["created_at"]),
                run,
                attempt,
                "success" if passed else "failure",
                target.method,
                _versions(folder),
            )
    return results


def find_state(
    github: GitHub, targets: Mapping[str, Target], pattern: str, now: datetime
) -> tuple[State, dict[str, str]]:
    """The state to go on from, and where it is from: `state`, `results` or `none`, and the state's run."""
    for artifact in github.states():
        with tempfile.TemporaryDirectory() as temp:
            run_id = artifact["workflow_run"]["id"]
            try:
                state = parse_state((github.files(artifact, temp) / FILE).read_text("utf-8"))
                return state, {"source": "state", "state-run": str(run_id)}
            except (OSError, ValueError) as error:
                print(
                    f"::warning::rotation: the {STATE} of run {run_id} is damaged: {escape_data(str(error))}"
                )
    state = {}
    for run in github.recent_runs(now):
        state = update(state, read_results(github, run["id"], run["run_attempt"], targets, pattern), now)
    return state, {"source": "results" if state else "none", "state-run": ""}


# The commands


def render_selection(legs: list[Leg], workflow: str) -> str:
    out = ["### Targets to test", ""]
    if not legs:
        return "\n".join([*out, "No target is due.", ""])
    out += ["| Target | Reason | To run it again |", "| --- | --- | --- |"]
    file = workflow.rpartition("/")[2]
    out += [
        f"| {leg.target.id} | {leg.reason} | `gh workflow run {file} -f target={leg.target.id}` |"
        for leg in legs
    ]
    return "\n".join(out) + "\n"


def _row(name: str, method: str, entry: Entry | None, due: str, note: str, now: datetime) -> str:
    run = entry.last_run if entry else None
    success = entry.last_success if entry else None
    cells = (
        cell(name),
        cell(method),
        f"{run.date.date()} {cell(run.result)}" if run else DASH,
        str(success.date.date()) if success else DASH,
        str(_days(success.date, now)) if success else DASH,
        due,
        cell(note),
    )
    return f"| {' | '.join(cells)} |"


def render_state(targets: Mapping[str, Target], state: State, retired: State, now: datetime) -> str:
    out = [
        "### Last tests per target",
        "",
        "| Target | Method | Last run | Last success | Age in days | Next due | Not tested because |",
        "| --- | --- | --- | --- | ---: | --- | --- |",
    ]
    for target in targets.values():
        entry = state.get(target.id)
        due = DASH
        if target.runnable:
            due = "now"
            if entry and entry.last_run:
                following = entry.last_run.date.date() + timedelta(days=_limits(target)[0])
                due = str(following) if following > now.date() else due
        name = target.id if target.platform == target.id else f"{target.platform} ({target.id})"
        note = "; ".join(filter(None, (target.blocked_by, target.evidence)))
        out.append(_row(name, target.method, entry, due, note, now))
    out += [_row(name, "retired", entry, DASH, "", now) for name, entry in retired.items()]
    return "\n".join(out) + "\n"


def _planned(text: str, targets: Mapping[str, Target]) -> list[Target]:
    try:
        names = [leg["id"] for leg in json.loads(text)["include"]]
    except (ValueError, TypeError, KeyError) as error:
        raise TargetError(f"planned is not the matrix of select: {error}") from error
    return [_known(name, targets) for name in names]


def _known(name: object, targets: Mapping[str, Target]) -> Target:
    if name not in targets:
        raise TargetError(f"planned or target: {name!r} is not in the platform matrix")
    return targets[name]


def _publish(summary: str) -> None:
    print(summary)
    with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as handle:
        handle.write(summary)


def select(github: GitHub, targets: dict[str, Target], args: argparse.Namespace, now: datetime) -> int:
    origin = {"source": "none", "state-run": ""}
    if args.target:
        target = _known(args.target, targets)
        if not target.runnable:
            raise TargetError(f"{target.id} cannot run: {target.blocked_by}")
        legs = [Leg(target, (), "asked for")]
    else:
        state, origin = find_state(github, targets, args.result_name, now)
        legs = choose(targets, state, now, args.max_legs)
    write_outputs(os.environ["GITHUB_OUTPUT"], outputs(legs, args.result_name) | origin)
    _publish(render_selection(legs, github.workflow))
    return 0


def record(github: GitHub, targets: dict[str, Target], args: argparse.Namespace, now: datetime) -> int:
    planned = _planned(args.planned, targets)
    run, attempt = int(os.environ["GITHUB_RUN_ID"]), int(os.environ["GITHUB_RUN_ATTEMPT"])
    state, origin = find_state(github, targets, args.result_name, now)
    results = {target.id: Result(now, run, attempt, "missing", target.method, "") for target in planned}
    wanted = {target.id: target for target in planned}
    results |= read_results(github, run, attempt, wanted, args.result_name)
    state = update(state, results, now)
    retired = {name: entry for name, entry in state.items() if name not in targets}
    known = {
        name: state.get(name, Entry(now, None, None))
        for name, target in targets.items()
        if target.runnable or name in state
    }
    Path(FILE).write_text(write_state(known), encoding="utf-8")
    write_outputs(os.environ["GITHUB_OUTPUT"], origin | {"state": str(Path(FILE).resolve())})
    _publish(render_state(targets, known, retired, now))
    overdue = late(targets, known, now)
    for name in overdue:
        most = targets[name].max_age_days
        print(f"::error::rotation: {name} has not passed for more than {most} days", file=sys.stderr)
    return 1 if overdue else 0


def check(targets: dict[str, Target], budget: int) -> int:
    if found := simulate(targets, budget):
        names = ", ".join(found)
        print(f"::error::rotation: max-legs {budget} is not enough to test in time: {names}", file=sys.stderr)
        return 1
    print(f"{budget} legs a night are enough for {sum(t.runnable for t in targets.values())} targets.")
    return 0


def _budget(text: str) -> int:
    if (value := int(text)) < 1:
        raise ValueError
    return value


def main(
    argv: list[str] | None = None,
    run: Runner = subprocess.run,
    sleep: Sleeper = time.sleep,
    now: datetime | None = None,
) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("command", choices=("select", "record", "check"))
    parser.add_argument("--targets", required=True, help="the platform matrix")
    parser.add_argument("--max-legs", type=_budget, default=MAX_LEGS, help="targets per run")
    parser.add_argument("--target", default="", help="select: only this one, whenever it last ran")
    parser.add_argument("--planned", default="", help="record: the matrix of select")
    parser.add_argument("--result-name", default=RESULT_NAME, help="test artifact of a leg, with {id}")
    args = parser.parse_args(argv)
    now = now or datetime.now(UTC)
    try:
        targets = parse_targets(Path(args.targets).read_text("utf-8"))
        if args.command == "check":
            return check(targets, args.max_legs)
        repository = os.environ["GITHUB_REPOSITORY"]
        workflow = os.environ["GITHUB_WORKFLOW_REF"].removeprefix(f"{repository}/").partition("@")[0]
        github = GitHub(repository, workflow, run, sleep)
        return (select if args.command == "select" else record)(github, targets, args, now)
    except (OSError, ValueError, Unavailable) as error:
        print(f"::error::rotation: {escape_data(str(error))}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
