"""The platform matrix: the systems a repository can test on, for the change planner and the rotation.

    {"schema": 1, "targets": [{"id": "alpine-3.25", "image": "alpine@sha256:...", "tags": ["musl"]}]}

Only `id` is required. `platform` is the name people read, `runs-on` the runner's label, `method` how
the target is tested, `interval_days` and `max_age_days` the rotation's. `blocker` says why a target
cannot run and `evidence` what is known about it otherwise. Other fields are ignored, because the file
is usually generated from an inventory that has more.
"""

import json
import re
from collections.abc import Iterable
from typing import NamedTuple

SCHEMA = 1
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
IMAGE = re.compile(r"[a-z0-9][A-Za-z0-9._:/-]*@sha256:[0-9a-f]{64}")
RESULT_NAME = re.compile(r"ci-tests-(unit|component|integration)-[A-Za-z0-9._-]*\{id\}[A-Za-z0-9._-]*")
NOT_RUNNABLE = ("real-device-only", "not-available")


class TargetError(ValueError):
    """The matrix can be read but says something wrong."""


class Target(NamedTuple):
    id: str
    platform: str
    image: str
    runs_on: str
    tags: frozenset[str]
    method: str
    interval_days: int | None
    max_age_days: int | None
    blocker: str
    evidence: str

    @property
    def blocked_by(self) -> str:
        """Why no job can test it, or nothing."""
        return self.blocker or (self.method if self.method in NOT_RUNNABLE else "")

    @property
    def runnable(self) -> bool:
        return not self.blocked_by


class Leg(NamedTuple):
    target: Target
    select: tuple[str, ...]
    reason: str


def _target(entry: object) -> Target:
    if not isinstance(entry, dict):
        raise TargetError(f"the target {entry!r} is not an object")
    name = entry.get("id")
    if not isinstance(name, str) or not NAME.fullmatch(name):
        raise TargetError(f"the target {name!r} has no usable id: letters, digits, '.', '_' and '-'")
    text = {}
    for key, default in (
        ("platform", name),
        ("image", ""),
        ("runs-on", "ubuntu-latest"),
        ("method", ""),
        ("blocker", ""),
        ("evidence", ""),
    ):
        text[key] = entry.get(key, default)
        if not isinstance(text[key], str):
            raise TargetError(f"target {name}: {key} is not a text")
    if text["image"] and not IMAGE.fullmatch(text["image"]):
        raise TargetError(f"target {name}: the image must be pinned by digest (image@sha256:<digest>)")
    if not NAME.fullmatch(text["runs-on"]):
        raise TargetError(f"target {name}: runs-on is not a runner label")
    tags = entry.get("tags", [])
    if not isinstance(tags, list) or not all(isinstance(tag, str) for tag in tags):
        raise TargetError(f"target {name}: tags is not a list of texts")
    days = {}
    for key in ("interval_days", "max_age_days"):
        days[key] = entry.get(key)
        if days[key] is not None and (type(days[key]) is not int or days[key] < 1):
            raise TargetError(f"target {name}: {key} is not a number of days")
    return Target(
        name,
        text["platform"],
        text["image"],
        text["runs-on"],
        frozenset(tags),
        text["method"],
        days["interval_days"],
        days["max_age_days"],
        text["blocker"],
        text["evidence"],
    )


def parse_targets(text: str) -> dict[str, Target]:
    """The targets by id, in the order of the file. Text that is no JSON is a JSONDecodeError."""
    data = json.loads(text)
    if not isinstance(data, dict) or data.get("schema") != SCHEMA:
        raise TargetError(f"the platform matrix is not an object with schema {SCHEMA}")
    entries = data.get("targets")
    if not isinstance(entries, list) or not entries:
        raise TargetError("the platform matrix has no list of targets")
    targets: dict[str, Target] = {}
    for entry in entries:
        target = _target(entry)
        if target.id in targets:
            raise TargetError(f"the platform matrix has {target.id!r} more than once")
        targets[target.id] = target
    return targets


def result_name(pattern: str, target: str) -> str:
    """The test artifact the leg of a target leaves."""
    if not RESULT_NAME.fullmatch(pattern):
        raise TargetError(f"result-name {pattern!r} is not ci-tests-<level>-<...> with one {{id}}")
    return pattern.replace("{id}", target)


def outputs(legs: Iterable[Leg], pattern: str) -> dict[str, str]:
    """The step outputs a workflow makes its matrix job and its report from."""
    include = [
        {
            "id": leg.target.id,
            "platform": leg.target.platform,
            "image": leg.target.image,
            "runs-on": leg.target.runs_on,
            "method": leg.target.method,
            "select": " ".join(leg.select),
            "reason": leg.reason,
        }
        for leg in legs
    ]
    return {
        "matrix": json.dumps({"include": include}, separators=(",", ":")),
        "legs": str(len(include)),
        "required-results": "\n".join(result_name(pattern, leg["id"]) for leg in include),
    }


def write_outputs(path: str, values: dict[str, str]) -> None:
    """Append step outputs; their lines hold checked names and JSON, so no line ends one early."""
    with open(path, "a", encoding="utf-8") as handle:
        for name, value in values.items():
            if "\n" in value:
                handle.write(f"{name}<<CI_OUTPUT_END\n{value}\nCI_OUTPUT_END\n")
            else:
                handle.write(f"{name}={value}\n")
