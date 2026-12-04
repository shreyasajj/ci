"""Check that every `uses:` is pinned to a full commit SHA and runs on Node 24.

`--allow-ref OWNER/REPO@REF` (repeatable) also accepts that one ref of that repository, for
example `shreyasajj/ci@latest`; every other action must still be pinned to a SHA.
"""

import argparse
import re
import subprocess
import sys
from pathlib import Path

USES_RE = re.compile(r"""^\s*(?:-\s+)?uses:\s*(?:"([^"]*)"|'([^']*)'|([^\s#]+))\s*(#.*)?$""")
SHA_REF_RE = re.compile(r"^[\w.-]+/[\w.-]+(?:/[^@\s]+)?@[0-9a-f]{40}$")
DOCKER_RE = re.compile(r"^docker://\S+@sha256:[0-9a-f]{64}$")
COMMENT_RE = re.compile(r"^#\s*(?:v?\d|(?:main|master)\s+\d{4}-\d{2}-\d{2})")
ALLOWED_RUNTIMES = {"node24", "composite", "docker"}
ALLOW_REF_RE = re.compile(r"^([\w.-]+/[\w.-]+)@([^\s@/]+(?:/[^\s@/]+)*)$")


LOOSE_USES_RE = re.compile(r"(?:^\s*(?:-\s+)?|[{,]\s*)uses\s*:\s*(.*)$")
BLOCK_HEADER_RE = re.compile(r"(?:^|[:\s-])[|>][+-]?\d?[+-]?\s*(?:#.*)?$")


def find_uses(text: str) -> list[tuple[int, str, str]]:
    """Return (line number, ref, trailing comment) for every `uses:` line.

    Lines inside block scalars (`run: |`, `description: >`) are skipped. A line with a
    `uses:` key that does not parse cleanly is returned with its raw value as the ref, so
    check_ref rejects it instead of it passing silently.
    """
    found = []
    block_indent: int | None = None
    for number, line in enumerate(text.splitlines(), start=1):
        if not line.strip():
            continue
        indent = len(line) - len(line.lstrip())
        if block_indent is not None:
            if indent > block_indent:
                continue
            block_indent = None
        if BLOCK_HEADER_RE.search(line) and not line.lstrip().startswith("#"):
            block_indent = indent + (2 if line.lstrip().startswith("- ") else 0)
        match = USES_RE.match(line)
        if match:
            ref = next(g for g in match.groups()[:3] if g is not None)
            found.append((number, ref, (match.group(4) or "").strip()))
            continue
        loose = LOOSE_USES_RE.search(line)
        if loose:
            raw = loose.group(1).split(" #")[0].strip().rstrip("},").strip()
            found.append((number, raw or "<empty>", ""))
    return found


def parse_allow_ref(value: str) -> tuple[str, str]:
    """Parse `OWNER/REPO@REF` into (`OWNER/REPO`, `REF`)."""
    match = ALLOW_REF_RE.match(value)
    if not match:
        raise argparse.ArgumentTypeError(f"{value!r} is not OWNER/REPO@REF")
    return match.group(1), match.group(2)


def is_allowed(ref: str, allowed: list[tuple[str, str]]) -> bool:
    """True when ref is OWNER/REPO[/path]@REF for one of the allowed (OWNER/REPO, REF) pairs."""
    target, _, version = ref.partition("@")
    repo = "/".join(target.split("/")[:2])
    return (repo, version) in allowed


def check_ref(ref: str, comment: str, allowed: list[tuple[str, str]] = ()) -> str | None:
    """Return a violation message for an unpinned ref, or None when it is allowed."""
    if ref.startswith(("./", "$/")) or is_allowed(ref, allowed):
        return None
    if ref.startswith("docker://"):
        if DOCKER_RE.match(ref):
            return None
        return f"{ref}: docker image must be pinned by @sha256:<64 hex> digest"
    if not SHA_REF_RE.match(ref):
        return f"{ref}: must be pinned to a full 40-character commit SHA"
    if not COMMENT_RE.match(comment):
        return f"{ref}: needs a version comment like '# v1.2.3' or '# main YYYY-MM-DD'"
    return None


def _gh(args: list[str]) -> str:
    result = subprocess.run(["gh", *args], capture_output=True, text=True, check=True)
    return result.stdout


def runtime(owner_repo_path: str, sha: str) -> str:
    """Return `runs.using` of the action's action.yml/action.yaml at the given commit."""
    owner, repo, *rest = owner_repo_path.split("/")
    prefix = "/".join(rest) + "/" if rest else ""
    last_error = None
    for name in ("action.yml", "action.yaml"):
        try:
            text = _gh(
                [
                    "api",
                    f"repos/{owner}/{repo}/contents/{prefix}{name}?ref={sha}",
                    "-H",
                    "Accept: application/vnd.github.raw+json",
                ]
            )
        except subprocess.CalledProcessError as err:
            last_error = (err.stderr or "").strip() or str(err)
            continue
        in_runs = False
        for line in text.splitlines():
            if re.match(r"^runs:\s*(#.*)?$", line):
                in_runs = True
            elif in_runs and (m := re.match(r"^\s+using:\s*['\"]?([\w.-]+)", line)):
                return m.group(1)
            elif in_runs and re.match(r"^[^\s#]", line):
                in_runs = False
        return "unknown"
    raise RuntimeError(f"could not look up {owner_repo_path}@{sha}: {last_error}")


def check_files(paths: list[Path], online: bool = False, allowed: list[tuple[str, str]] = ()) -> list[str]:
    """Return `file:line: message` for every violation in the given files."""
    problems = []
    cache: dict[str, str] = {}
    for path in paths:
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as err:
            problems.append(f"{path}:0: cannot read file: {err}")
            continue
        for number, ref, comment in find_uses(text):
            message = check_ref(ref, comment, allowed)
            if message:
                problems.append(f"{path}:{number}: {message}")
                continue
            if not online or ref.startswith(("./", "$/", "docker://")):
                continue
            target, sha = ref.split("@")
            if "/.github/workflows/" in target:
                continue
            if ref not in cache:
                try:
                    cache[ref] = runtime(target, sha)
                except (RuntimeError, OSError) as err:
                    cache[ref] = f"error: {err}"
            using = cache[ref]
            if using not in ALLOWED_RUNTIMES:
                problems.append(f"{path}:{number}: {target} runs on {using}")
    return problems


def expand(paths: list[str]) -> list[Path]:
    files: list[Path] = []
    for item in paths:
        p = Path(item)
        if p.is_dir():
            files += sorted(f for f in p.rglob("*") if f.suffix in (".yml", ".yaml"))
        else:
            files.append(p)
    return files


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--online", action="store_true", help="also check runs.using via gh")
    parser.add_argument(
        "--allow-ref",
        action="append",
        default=[],
        type=parse_allow_ref,
        metavar="OWNER/REPO@REF",
        help="also accept this ref of this repository (repeatable)",
    )
    parser.add_argument("paths", nargs="+")
    args = parser.parse_args(argv)
    problems = check_files(expand(args.paths), args.online, args.allow_ref)
    for problem in problems:
        print(problem)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
