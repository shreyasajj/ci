"""Validate KEY=VALUE lines and append them to $GITHUB_ENV."""

import argparse
import os
import re
import sys

KEY_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


def parse_env_lines(text: str) -> list[str]:
    """Return the KEY=VALUE lines of text; blank and `#` lines are skipped.

    Leading whitespace is dropped, the value is kept as written. Errors name the line
    number and never include the value.
    """
    lines = []
    for number, raw in enumerate(text.splitlines(), start=1):
        line = raw.lstrip()
        if not line or line.startswith("#"):
            continue
        key, sep, _ = line.partition("=")
        if not sep or not KEY_RE.fullmatch(key):
            shown = key if sep else "(no '=')"
            raise ValueError(f"env line {number} must look like KEY=VALUE, got the key {shown!r}")
        lines.append(line)
    return lines


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--lines", required=True, help="newline separated KEY=VALUE lines")
    parser.add_argument("--file", default=os.environ.get("GITHUB_ENV"), help="default: $GITHUB_ENV")
    args = parser.parse_args(argv)
    if not args.file:
        print("::error::no --file given and GITHUB_ENV is not set", file=sys.stderr)
        return 2
    try:
        lines = parse_env_lines(args.lines)
    except ValueError as exc:
        print(f"::error::{exc}", file=sys.stderr)
        return 1
    if lines:
        with open(args.file, "a", encoding="utf-8") as handle:
            handle.write("".join(f"{line}\n" for line in lines))
    return 0


if __name__ == "__main__":
    sys.exit(main())
