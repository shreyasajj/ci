"""Run a list of named shell checks and render a Markdown result table."""

import argparse
import os
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from markdown import cell, code_block


@dataclass
class Check:
    name: str
    command: str


@dataclass
class CheckResult:
    name: str
    outcome: Literal["success", "failure"]
    log: Path


def parse_checks(text: str) -> list[Check]:
    """Parse one `name: command` per line; blank and `#` lines are ignored."""
    checks: list[Check] = []
    seen: set[str] = set()
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        name, sep, command = line.partition(": ")
        name = name.strip()
        if not sep or not name:
            raise ValueError(f"check needs a 'name: command' form: {line!r}")
        if name in seen:
            raise ValueError(f"duplicate check name: {name}")
        seen.add(name)
        checks.append(Check(name, command.strip()))
    return checks


def _log_name(name: str) -> str:
    return "".join(c if c.isalnum() or c in "-_." else "_" for c in name) + ".log"


def run_check(check: Check, log_dir: Path, cwd: Path) -> CheckResult:
    """Run one check, streaming its output to stdout (grouped) and to a log file."""
    base = _log_name(check.name)
    log = log_dir / base
    n = 1
    while log.exists():  # distinct names can sanitize to the same file name
        n += 1
        log = log_dir / f"{n}-{base}"
    print(f"::group::{check.name}", flush=True)
    with log.open("wb") as handle:
        try:
            proc = subprocess.Popen(
                ["bash", "-eo", "pipefail", "-c", check.command],
                cwd=cwd,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
            )
        except OSError as exc:
            message = f"could not start the check: {exc}\n"
            handle.write(message.encode())
            sys.stdout.write(message)
            print("::endgroup::", flush=True)
            return CheckResult(check.name, "failure", log)
        assert proc.stdout is not None
        for chunk in iter(lambda: proc.stdout.readline(), b""):
            handle.write(chunk)
            sys.stdout.write(chunk.decode("utf-8", errors="replace"))
            sys.stdout.flush()
        code = proc.wait()
    print("::endgroup::", flush=True)
    return CheckResult(check.name, "success" if code == 0 else "failure", log)


def render(title: str, results: list[CheckResult]) -> str:
    out = [f"## {title}", "", "| Check | Result |", "|---|---|"]
    details: list[str] = []
    for r in results:
        passed = r.outcome == "success"
        out.append(f"| {cell(r.name)} | {'✅ passed' if passed else '❌ failed'} |")
        if passed:
            continue
        text = r.log.read_text(encoding="utf-8", errors="replace") if r.log.exists() else ""
        if text.strip():
            lines = text.rstrip("\n")
            count = len(lines.split("\n"))
            details.append(
                f"<details><summary>{cell(r.name)} ({count} lines of output)</summary>\n\n"
                f"{code_block(lines)}\n\n</details>\n"
            )
        else:
            details.append(
                f"<details><summary>{cell(r.name)} (no output)</summary>\n\n"
                "The check produced no output.\n\n</details>\n"
            )
    out.append("")
    if details:
        out += ["### Output of the failed checks", "", *details]
    return "\n".join(out) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--title", required=True)
    parser.add_argument("--checks", required=True)
    parser.add_argument("--cwd", default=".")
    parser.add_argument("--summary", default=os.environ.get("GITHUB_STEP_SUMMARY"))
    args = parser.parse_args(argv)
    try:
        checks = parse_checks(args.checks)
    except ValueError as exc:
        print(f"::error::{exc}", file=sys.stderr)
        return 2
    with tempfile.TemporaryDirectory() as tmp:
        results = [run_check(c, Path(tmp), Path(args.cwd)) for c in checks]
        text = render(args.title, results)
    if args.summary:
        with open(args.summary, "a", encoding="utf-8") as handle:
            handle.write(text)
    else:
        sys.stdout.write(text)
    return 1 if any(r.outcome == "failure" for r in results) else 0


if __name__ == "__main__":
    sys.exit(main())
