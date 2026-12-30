"""Decide which platforms a change is tested on, from the files it changes.

The rules (TOML) sort paths into classes. A class asks for nothing (`plan = "none"`), for everything
(`plan = "expand"`) or for capabilities, and a capability says which kinds of platform show that it
works. Doubt always adds platforms: a path no class knows, an unknown or empty diff, and a change of
the rules themselves plan every platform of the tier. Rules that contradict themselves are an error.

Each need takes the first platform of the tier that has its tags. That can be one platform more than
the smallest set, but a further changed file can then never remove one.
"""

import argparse
import json
import os
import re
import subprocess
import sys
import tomllib
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import NamedTuple

from annotations import escape_data
from forbid_hosts import glob_pattern
from markdown import cap_lines, cell
from platform_targets import NAME, Leg, Target, TargetError, outputs, parse_targets, write_outputs

SCHEMA = 1
UNKNOWN = "unknown"
MODES = ("auto", "expand", "none")
RESULT_NAME = "ci-tests-integration-platform-{id}-integration"
MAX_ROWS = 100
DASH = "–"
UNREADABLE = (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError, json.JSONDecodeError)


class RulesError(ValueError):
    """The rules can be read but say something wrong."""


class PathClass(NamedTuple):
    name: str
    patterns: tuple[re.Pattern[str], ...]
    plan: str
    capabilities: tuple[str, ...]


class Need(NamedTuple):
    target: str
    select: str


class Capability(NamedTuple):
    name: str
    needs: tuple[Need, ...]
    negative: tuple[str, ...]


class Rules(NamedTuple):
    classes: tuple[PathClass, ...]
    capabilities: dict[str, Capability]
    tier: tuple[str, ...]


class Plan(NamedTuple):
    paths: dict[str, list[str]]
    classes: list[str]
    capabilities: list[str]
    expanded: str
    legs: list[Leg]


def _table(data: dict, key: str, where: str) -> dict:
    value = data.get(key)
    if not isinstance(value, dict) or not value:
        raise RulesError(f"{where} has no table {key}")
    return value


def _texts(value: object, where: str) -> tuple[str, ...]:
    if not isinstance(value, list) or not value or not all(isinstance(text, str) for text in value):
        raise RulesError(f"{where} is not a list of texts")
    return tuple(value)


def _names(value: object, where: str) -> tuple[str, ...]:
    names = _texts(value, where)
    for name in names:
        if not NAME.fullmatch(name):
            raise RulesError(f"{where}: {name!r} may have only letters, digits, '.', '_' and '-'")
    return names


def _only(data: dict, keys: Iterable[str], where: str) -> None:
    if other := sorted(set(data) - set(keys)):
        raise RulesError(f"{where} has the unknown key {', '.join(other)}")


def _parse_class(name: str, data: object, capabilities: Iterable[str]) -> PathClass:
    where = f"class {name}"
    if not NAME.fullmatch(name) or not isinstance(data, dict):
        raise RulesError(f"the class {name!r} is not a table with a plain name")
    if name == UNKNOWN:
        if data != {"plan": "expand"}:
            raise RulesError(f'class {UNKNOWN} is for the paths no class has: it can only be plan = "expand"')
        return PathClass(name, (), "expand", ())
    _only(data, ("paths", "plan", "capabilities"), where)
    patterns = tuple(glob_pattern(path) for path in _texts(data.get("paths"), f"{where}: paths"))
    if ("plan" in data) == ("capabilities" in data):
        raise RulesError(f"{where} needs either plan or capabilities")
    if "plan" in data:
        if data["plan"] not in ("none", "expand"):
            raise RulesError(f'{where}: plan is neither "none" nor "expand"')
        return PathClass(name, patterns, data["plan"], ())
    wanted = _names(data["capabilities"], f"{where}: capabilities")
    for capability in wanted:
        if capability not in capabilities:
            raise RulesError(f"{where} asks for the capability {capability!r}, which is not defined")
    return PathClass(name, patterns, "", wanted)


def _parse_capability(name: str, data: object, tier: Sequence[Target]) -> Capability:
    where = f"capability {name}"
    if not NAME.fullmatch(name) or not isinstance(data, dict):
        raise RulesError(f"the capability {name!r} is not a table with a plain name")
    _only(data, ("needs", "negative"), where)
    needs = data.get("needs")
    if not isinstance(needs, list) or not needs:
        raise RulesError(f"{where} has no needs")
    found = []
    for need in needs:
        if not isinstance(need, dict) or set(need) != {"tags", "select"}:
            raise RulesError(f"{where}: a need is a table with tags and select")
        tags = _texts(need["tags"], f"{where}: tags")
        select = _names([need["select"]], f"{where}: select")[0]
        target = next((target for target in tier if target.tags.issuperset(tags)), None)
        if target is None:
            raise RulesError(f"{where}: no target of tiers.pr has the tags {', '.join(tags)}")
        found.append(Need(target.id, select))
    negative = _names(data["negative"], f"{where}: negative") if "negative" in data else ()
    return Capability(name, tuple(found), negative)


def _runnable(name: str, targets: dict[str, Target], where: str) -> Target:
    if name not in targets:
        raise RulesError(f"{where}: {name!r} is not in the platform matrix")
    if not targets[name].runnable:
        raise RulesError(f"{where}: {name} cannot run: {targets[name].blocked_by}")
    return targets[name]


def parse_rules(text: str, targets: dict[str, Target]) -> Rules:
    """The rules, checked against the platforms. Text that is no TOML is a TOMLDecodeError."""
    data = tomllib.loads(text)
    _only(data, ("schema", "classes", "capabilities", "tiers"), "the file")
    if data.get("schema") != SCHEMA:
        raise RulesError(f"the file's schema is not {SCHEMA}")
    tiers = _table(data, "tiers", "the file")
    _only(tiers, ("pr",), "tiers")
    names = _names(tiers.get("pr"), "tiers.pr")
    if len(set(names)) != len(names):
        raise RulesError("tiers.pr has a target more than once")
    tier = [_runnable(name, targets, "tiers.pr") for name in names]
    capabilities = {
        name: _parse_capability(name, entry, tier)
        for name, entry in _table(data, "capabilities", "the file").items()
    }
    classes = tuple(
        _parse_class(name, entry, capabilities) for name, entry in _table(data, "classes", "the file").items()
    )
    return Rules(classes, capabilities, names)


def classify(rules: Rules, path: str) -> list[str]:
    """Every class the path belongs to, or `unknown`."""
    found = [
        entry.name for entry in rules.classes if any(pattern.fullmatch(path) for pattern in entry.patterns)
    ]
    return found or [UNKNOWN]


def _expanded(rules: Rules, paths: list[str] | None, mode: str, classes: list[str]) -> str:
    """Why the whole tier is planned, or nothing."""
    if mode == "expand":
        return "expanded: mode"
    if paths is None:
        return "expanded: the changed files are not known"
    if not paths:
        return "expanded: no file changed"
    plans = {entry.name: entry.plan for entry in rules.classes} | {UNKNOWN: "expand"}
    reasons = [name for name in classes if plans[name] == "expand"]
    return f"expanded: class {', '.join(reasons)}" if reasons else ""


def make_plan(
    rules: Rules,
    targets: dict[str, Target],
    paths: list[str] | None,
    mode: str = "auto",
    force: Sequence[str] = (),
    doubt: str = "",
) -> Plan:
    """The platforms for the changed paths; None when they are not known. In the mode auto, a doubt about
    the rules themselves plans the whole tier."""
    capabilities = list(rules.capabilities.values())
    everything = tuple(
        dict.fromkeys(
            [need.select for entry in capabilities for need in entry.needs]
            + [name for entry in capabilities for name in entry.negative]
        )
    )
    by_path = {path: classify(rules, path) for path in sorted(set(paths or ()))}
    found = {name for names in by_path.values() for name in names}
    classes = [entry.name for entry in rules.classes if entry.name in found]
    if UNKNOWN in found and UNKNOWN not in classes:
        classes.append(UNKNOWN)
    wanted = {name for entry in rules.classes if entry.name in found for name in entry.capabilities}

    selected: dict[str, set[str]] = {}
    reasons: dict[str, list[str]] = {}
    expanded = "" if mode == "none" else _expanded(rules, paths, mode, classes)
    if doubt and mode == "auto":
        expanded = f"expanded: {doubt}"
    if expanded:
        selected = {name: set(everything) for name in rules.tier}
        reasons = {name: [expanded] for name in rules.tier}
    elif mode == "auto":
        for entry in capabilities:
            if entry.name not in wanted:
                continue
            for need in entry.needs:
                selected.setdefault(need.target, set()).update((need.select, *entry.negative))
                because = reasons.setdefault(need.target, [])
                if entry.name not in because:
                    because.append(entry.name)
    for name in force:
        _runnable(name, targets, "force")
        selected[name] = set(everything)
        reasons.setdefault(name, []).append("forced")
    order = [name for name in dict.fromkeys((*rules.tier, *force)) if name in selected]
    legs = [
        Leg(
            targets[name],
            tuple(choice for choice in everything if choice in selected[name]),
            ", ".join(reasons[name]),
        )
        for name in order
    ]
    return Plan(
        by_path, classes, [entry.name for entry in capabilities if entry.name in wanted], expanded, legs
    )


def _git(*args: str) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(["git", *args], check=False, capture_output=True)


def changed_paths(base: str) -> list[str] | None:
    """The files that differ between the base commit and HEAD, a renamed one by both names; None when
    there is no such commit."""
    if not re.fullmatch(r"[0-9a-f]{40}", base) or base == "0" * 40:
        return None
    if _git("cat-file", "-e", f"{base}^{{commit}}").returncode:
        # A depth would cut the history of a complete clone.
        shallow = _git("rev-parse", "--is-shallow-repository").stdout.strip() == b"true"
        _git("fetch", "--no-tags", "--quiet", *(["--depth=1"] if shallow else []), "origin", base)
    diff = _git("diff", "--name-only", "--no-renames", "-z", base, "HEAD")
    return None if diff.returncode else _paths(diff.stdout)


def _paths(output: bytes) -> list[str]:
    return [path.decode("utf-8", "replace") for path in output.split(b"\0") if path]


def _load(rules: str, targets: str) -> tuple[Rules, dict[str, Target]]:
    platforms = parse_targets(targets)
    return parse_rules(rules, platforms), platforms


def load(rules: str, targets: str, base: str) -> tuple[Rules, dict[str, Target], bool]:
    """The rules and platforms of the checkout, or of the base commit when they cannot be read, and
    whether they are the checkout's."""
    try:
        return *_load(Path(rules).read_text("utf-8"), Path(targets).read_text("utf-8")), True
    except UNREADABLE as error:
        print(f"::warning::change-plan: {escape_data(str(error))}; trying the rules of the base commit")
        shown = [_git("show", f"{base}:{path}") for path in (rules, targets)]
        if not base or any(result.returncode for result in shown):
            raise
        return *_load(*(result.stdout.decode("utf-8") for result in shown)), False


def render(plan: Plan, rules: Rules) -> str:
    out = ["### Platforms for this change", ""]
    if plan.expanded:
        out += [f"Every platform of the tier ({plan.expanded}).", ""]
    if plan.legs:
        out += ["| Platform | Selected tests | Reason |", "| --- | --- | --- |"]
        out += [f"| {leg.target.id} | {' '.join(leg.select) or DASH} | {leg.reason} |" for leg in plan.legs]
    else:
        out.append("No platform leg is needed.")
    if plan.paths:
        wanted = {entry.name: entry.capabilities for entry in rules.classes}
        legs = {leg.target.id for leg in plan.legs}
        rows = []
        for path, classes in plan.paths.items():
            names = list(dict.fromkeys(name for entry in classes for name in wanted.get(entry, ())))
            chosen = {need.target for name in names for need in rules.capabilities[name].needs} & legs
            places = "all" if plan.expanded else ", ".join(name for name in rules.tier if name in chosen)
            rows.append(
                f"| {cell(path)} | {', '.join(classes)} | {', '.join(names) or DASH} | {places or DASH} |"
            )
        note = f"\n{len(rows) - MAX_ROWS} more changed files."
        out += ["", "| Changed file | Class | Capability | Platforms |", "| --- | --- | --- | --- |"]
        out += cap_lines(rows, MAX_ROWS, note)
    return "\n".join(out) + "\n"


def unclassified(rules: Rules) -> list[str]:
    """The tracked files no class has."""
    return [path for path in _paths(_git("ls-files", "-z").stdout) if classify(rules, path) == [UNKNOWN]]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rules", required=True, help="the rules, relative to the repository")
    parser.add_argument("--targets", required=True, help="the platform matrix, relative to the repository")
    parser.add_argument("--base", default="", help="commit to compare HEAD with; empty: not known")
    parser.add_argument("--mode", default="auto", choices=MODES)
    parser.add_argument("--force", default="", help="space separated ids of further targets")
    parser.add_argument("--result-name", default=RESULT_NAME, help="test artifact of a leg, with {id}")
    parser.add_argument("--check", action="store_true", help="also fail for a tracked file without a class")
    parser.add_argument("--plan", default="ci-plan.json", help="file to write the plan to")
    args = parser.parse_args(argv)
    try:
        paths = changed_paths(args.base)  # first, because it fetches a missing base commit
        rules, targets, own = load(args.rules, args.targets, args.base)
        missing = unclassified(rules) if args.check else []
        if missing:
            raise RulesError(f"no class has {', '.join(missing[:20])} ({len(missing)} tracked files)")
        # Whatever class the rules give themselves: a change of them is judged by none of them.
        changed = not own or bool({args.rules, args.targets} & set(paths or ()))
        doubt = "the rules or the platform matrix changed" if changed else ""
        plan = make_plan(rules, targets, paths, args.mode, args.force.split(), doubt)
        values = outputs(plan.legs, args.result_name)
    except (*UNREADABLE, RulesError, TargetError) as error:
        print(f"::error::change-plan: {escape_data(str(error))}", file=sys.stderr)
        return 1
    values["classes"] = " ".join(plan.classes)
    summary = render(plan, rules)
    print(summary)
    write_outputs(os.environ["GITHUB_OUTPUT"], values)
    with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as handle:
        handle.write(summary)
    document = {
        "schema": SCHEMA,
        "mode": args.mode,
        "expanded": plan.expanded,
        "paths": plan.paths,
        "classes": plan.classes,
        "capabilities": plan.capabilities,
        "matrix": json.loads(values["matrix"]),
        "required-results": values["required-results"].splitlines(),
    }
    Path(args.plan).write_text(json.dumps(document, indent=1) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
