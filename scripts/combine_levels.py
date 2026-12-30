"""Check the combine-levels input of a language workflow: which levels share one job."""

import argparse
import sys


def parse(value: str, allowed: str, configured: str) -> list[str]:
    """The levels of value, a space separated list; ValueError says what is wrong with it.

    `allowed` are the names the workflow can combine and `configured` those the caller gave a
    command. Only spaces separate, because the workflow's conditions look for ` <level> `.
    """
    levels = [name for name in value.split(" ") if name]
    for name in levels:
        if name not in allowed.split():
            raise ValueError(f"has the unknown name {name!r}; use {', '.join(allowed.split())}")
    if len(set(levels)) != len(levels):
        raise ValueError(f"names a level more than once: {value.strip()}")
    if len(levels) < 2:
        raise ValueError("needs at least two names, separated by spaces")
    empty = [name for name in levels if name not in configured.split()]
    if empty:
        raise ValueError(f"names levels this call does not run: the input {', '.join(empty)} is empty")
    return levels


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--levels", required=True, help="the combine-levels input")
    parser.add_argument("--allowed", required=True, help="names the workflow can combine")
    parser.add_argument("--configured", required=True, help="names whose input is not empty")
    args = parser.parse_args(argv)
    try:
        levels = parse(args.levels, args.allowed, args.configured)
    except ValueError as error:
        print(f"::error::combine-levels {error}", file=sys.stderr)
        return 1
    print(f"One job runs {', '.join(levels)}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
