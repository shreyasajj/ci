"""A small reader of the workflow and action files for the tests: the development tools have no YAML
library. It knows the layout these files use (two spaces per level), not YAML in general."""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def body(lines: list[str], indent: int, key: str) -> list[str]:
    """The lines below `key:` at this indent, up to the next line that is not deeper."""
    start = next((n for n, line in enumerate(lines) if line.rstrip() == f"{' ' * indent}{key}:"), None)
    if start is None:
        return []
    found = []
    for line in lines[start + 1 :]:
        if line.strip() and len(line) - len(line.lstrip()) <= indent:
            break
        found.append(line)
    return found


def entries(lines: list[str], indent: int) -> dict[str, list[str]]:
    """Each `key:` at this indent with its own text and the deeper lines below it."""
    found: dict[str, list[str]] = {}
    key = None
    for line in lines:
        depth = len(line) - len(line.lstrip())
        if not line.strip() or (line.lstrip().startswith("#") and depth <= indent):
            continue
        match = re.fullmatch(rf" {{{indent}}}([\w-]+):(?: (.*))?", line.rstrip())
        if match:
            key = match[1]
            found[key] = [match[2] or ""]
        elif key is not None:
            found[key].append(line.strip())
    return found


def inputs(path: Path) -> dict[str, dict[str, str]]:
    """The type, default and required of each input of a reusable workflow or a composite action."""
    lines = path.read_text(encoding="utf-8").splitlines()
    call = body(body(lines, 0, "on"), 2, "workflow_call")
    indent = 4 if call else 0
    result = {}
    for name in entries(body(call or lines, indent, "inputs"), indent + 2):
        fields = entries(body(body(call or lines, indent, "inputs"), indent + 2, name), indent + 4)
        result[name] = {
            field: "\n".join(fields[field]) for field in ("type", "default", "required") if field in fields
        }
    return result


def jobs(path: Path) -> dict[str, list[str]]:
    """The step names of each job of a workflow, in order."""
    lines = path.read_text(encoding="utf-8").splitlines()
    section = body(lines, 0, "jobs")
    return {
        job: [
            match[1]
            for line in body(section, 2, job)
            if (match := re.fullmatch(r" {6}- (?:name|uses): (.+)", line))
        ]
        for job in entries(section, 2)
    }


def job_names(path: Path) -> dict[str, str]:
    """The `name:` of each job that has one; a job without one is shown by its id."""
    section = body(path.read_text(encoding="utf-8").splitlines(), 0, "jobs")
    fields = {job: entries(body(section, 2, job), 4) for job in entries(section, 2)}
    return {job: found["name"][0] for job, found in fields.items() if "name" in found}
