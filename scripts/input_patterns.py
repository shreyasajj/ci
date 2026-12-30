"""Turn the download-artifacts lines into the one pattern actions/download-artifact takes."""

import argparse
import os
import re
import sys

PATTERN_RE = re.compile(r"[A-Za-z0-9._*?-]+")


def combine(lines: str) -> str:
    """One glob that matches what any of the lines does."""
    patterns = list(dict.fromkeys(filter(None, (line.strip() for line in lines.splitlines()))))
    for pattern in patterns:
        if not PATTERN_RE.fullmatch(pattern):
            raise ValueError(f"{pattern!r} may have only letters, digits, '.', '_', '-', '*' and '?'")
    if not patterns:
        raise ValueError("there is no artifact name")
    # Braces around a single name would be taken as part of it.
    return patterns[0] if len(patterns) == 1 else f"{{{','.join(patterns)}}}"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--patterns", required=True, help="newline list of artifact names or globs")
    args = parser.parse_args(argv)
    try:
        pattern = combine(args.patterns)
    except ValueError as error:
        print(f"::error::download-artifacts: {error}", file=sys.stderr)
        return 1
    with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as handle:
        handle.write(f"pattern={pattern}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
