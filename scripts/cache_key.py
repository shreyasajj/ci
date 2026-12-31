"""One slot of the Actions cache: its exact key, who may save it, and what may be in it.

plan    computes the key and whether this run may save, for actions/cache/restore;
check   after a restore, keeps the content only when it was saved from the same ingredients;
seal    before actions/cache/save, records the ingredients and refuses content never to be cached.

The key is `<name>-<hash>[-<slot>][-<suffix>]`. The hash covers the ingredients: the runner's system and
architecture, the container image, the content of the key files and the output of the key
commands. They are kept in `<first path>/.ci-cache-key.json`, so a cache made from anything else
is never used, whatever its key says.
"""

import argparse
import fnmatch
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from collections.abc import Mapping
from pathlib import Path

MANIFEST = ".ci-cache-key.json"
NAME_RE = re.compile(r"[A-Za-z0-9._-]+")
POLICIES = ("default-branch", "never", "always")
# Events that run the default branch's own code when its ref is the default branch.
TRUSTED_EVENTS = ("push", "schedule", "workflow_dispatch")
# Test results, credentials, signing material and virtual environments, by the name of any part of
# a path. A result from a cache would pass for a test that ran.
NEVER = [
    ".git",
    ".ssh",
    ".gnupg",
    ".docker",
    ".aws",
    ".kube",
    ".config",
    ".env",
    ".env.*",
    ".netrc",
    ".npmrc",
    ".pypirc",
    ".git-credentials",
    "git-credentials-*",
    "*.pem",
    "*.key",
    "*.p12",
    "*.pfx",
    "*.jks",
    "*.keystore",
    "id_rsa*",
    "id_ed25519*",
    "id_ecdsa*",
    ".venv",
    "venv",
    "pyvenv.cfg",
    "ci-out-*",
    "junit*.xml",
    "TEST-*.xml",
    "coverage.xml",
    "cobertura*.xml",
    ".coverage",
    ".coverage.*",
    "*.gcda",
    "outcome.json",
]
DELIMITER = "CI_CACHE_PATHS"


def forbidden(parts: tuple[str, ...]) -> str | None:
    """The first part that is never to be cached."""
    return next((part for part in parts if any(fnmatch.fnmatch(part, name) for name in NEVER)), None)


def resolve(lines: str, workspace: Path, temp: Path) -> list[Path]:
    """The absolute cache paths: below the workspace, or `$RUNNER_TEMP/...`; ValueError otherwise."""
    paths = []
    for line in (raw.strip() for raw in lines.splitlines()):
        if not line:
            continue
        match = re.match(r"\$(?:RUNNER_TEMP|\{RUNNER_TEMP\})(?:/|$)", line)
        base, rest = (temp, line[match.end() :]) if match else (workspace, line)
        if re.search(r"[$*?\[\]~!]", rest) or rest.startswith("/"):
            raise ValueError(
                f"the path {line!r} must be relative to the workspace or start with $RUNNER_TEMP/"
            )
        path = Path(os.path.normpath(base / rest))
        inside = path.is_relative_to(base) and path.resolve().is_relative_to(base.resolve())
        if path == base or not inside:
            raise ValueError(f"the path {line!r} is not below the workspace or $RUNNER_TEMP")
        if name := forbidden(path.relative_to(base).parts):
            raise ValueError(f"the path {line!r} has {name!r}, which is never cached")
        paths.append(path)
    if not paths:
        raise ValueError("there is no path to cache")
    return paths


def files_hashes(globs: str, workspace: Path) -> dict[str, str]:
    """SHA-256 of each file the globs match, by path; a glob without a file is an error."""
    found: dict[str, str] = {}
    for pattern in filter(None, (raw.strip() for raw in globs.splitlines())):
        if pattern.startswith("/") or ".." in Path(pattern).parts:
            raise ValueError(f"the key files {pattern!r} must be below the workspace")
        files = [path for path in workspace.glob(pattern) if path.is_file()]
        if not files:
            raise ValueError(f"the key files {pattern!r} match no file")
        for path in files:
            found[path.relative_to(workspace).as_posix()] = hashlib.sha256(path.read_bytes()).hexdigest()
    return dict(sorted(found.items()))


def commands_output(commands: str, directory: Path) -> dict[str, str]:
    """The output of each command, by command; a failing command is an error."""
    outputs = {}
    for command in filter(None, (raw.strip() for raw in commands.splitlines())):
        done = subprocess.run(
            ["bash", "-eo", "pipefail", "-c", command],
            cwd=directory,
            stdout=subprocess.PIPE,
            text=True,
            check=False,
        )
        if done.returncode:
            raise ValueError(f"the key command {command!r} failed with status {done.returncode}")
        outputs[command] = done.stdout.strip()
    return outputs


def digest(ingredients: Mapping[str, object]) -> str:
    return hashlib.sha256(json.dumps(ingredients, sort_keys=True).encode()).hexdigest()[:16]


def may_save(policy: str, event: str, ref: str, default_branch: str) -> bool:
    """Whether this run may write the cache.

    default-branch: only the default branch's own pushes, schedules and manual runs. Every branch
    reads what the default branch saved, so nothing else may write there.
    """
    if policy not in POLICIES:
        raise ValueError(f"cache-save must be one of {', '.join(POLICIES)}, got {policy!r}")
    if policy != "default-branch":
        return policy == "always"
    # A schedule always runs on the default branch, and its event need not name that branch.
    on_default = event == "schedule" or (default_branch != "" and ref == f"refs/heads/{default_branch}")
    return event in TRUSTED_EVENTS and on_default


def remove(path: Path) -> None:
    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path)
    else:
        path.unlink(missing_ok=True)


def check(paths: list[Path], ingredients: object) -> bool:
    """Whether the restored content was saved from these ingredients; if not, it is deleted."""
    try:
        same = json.loads((paths[0] / MANIFEST).read_text(encoding="utf-8")) == ingredients
    except (OSError, ValueError):
        same = False
    if not same:
        for path in paths:
            remove(path)
    return same


def seal(paths: list[Path], ingredients: object) -> str:
    """Write the ingredients into the first path; the reason not to save, or ""."""
    if not paths[0].is_dir():
        return f"{paths[0]} is not a directory, so there is nothing to save"
    for path in paths:
        for found in [path, *path.rglob("*")]:
            if name := forbidden(found.relative_to(path.parent).parts):
                return f"{found} has {name!r}, which is never cached"
    (paths[0] / MANIFEST).write_text(json.dumps(ingredients, indent=1, sort_keys=True), encoding="utf-8")
    return ""


def plan(args: argparse.Namespace, env: Mapping[str, str]) -> list[str]:
    """The step outputs of plan, and the summary."""
    workspace = Path(env["GITHUB_WORKSPACE"])
    if not NAME_RE.fullmatch(args.name):
        raise ValueError(f"cache-key must be letters, digits, '.', '_' or '-', got {args.name!r}")
    if args.suffix and not NAME_RE.fullmatch(args.suffix):
        raise ValueError(f"cache-key-suffix must be letters, digits, '.', '_' or '-', got {args.suffix!r}")
    if args.slot and not NAME_RE.fullmatch(args.slot):
        raise ValueError(f"slot must be letters, digits, '.', '_' or '-', got {args.slot!r}")
    paths = resolve(args.paths, workspace, Path(env["RUNNER_TEMP"]))
    save = may_save(args.save, env["GITHUB_EVENT_NAME"], env["GITHUB_REF"], args.default_branch)
    ingredients = {
        "runner": f"{env['RUNNER_OS']} {env['RUNNER_ARCH']}",
        "container": args.container or "host",
        "files": files_hashes(args.files, workspace),
        "commands": commands_output(args.commands, workspace / args.directory),
    }
    shared = f"{args.name}-{digest(ingredients)}"
    own = f"{shared}-{args.slot}" if args.slot else shared
    key = f"{own}-{args.suffix}" if args.suffix else own
    # The newest of its own entries, then the newest of any slot.
    wanted = args.restore_prefix == "true" and args.suffix
    restore_keys = dict.fromkeys([f"{own}-", f"{shared}-"]) if wanted else {}
    text = json.dumps(ingredients, indent=1, sort_keys=True)
    print(f"key: {key}\nthis run may save it: {'yes' if save else 'no'}\n{text}")
    if summary := env.get("GITHUB_STEP_SUMMARY"):
        with open(summary, "a", encoding="utf-8") as handle:
            handle.write(f"<details><summary>Cache key <code>{key}</code></summary>\n\n")
            handle.write("".join(f"    {line}\n" for line in text.splitlines()) + "\n</details>\n\n")
    return [
        f"key={key}",
        f"restore-keys<<{DELIMITER}",
        *restore_keys,
        DELIMITER,
        f"save={'true' if save else 'false'}",
        f"ingredients={json.dumps(ingredients, sort_keys=True)}",
        f"paths<<{DELIMITER}",
        *map(str, paths),
        DELIMITER,
    ]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    commands = parser.add_subparsers(dest="command", required=True)
    planning = commands.add_parser("plan")
    planning.add_argument("--name", required=True)
    planning.add_argument("--paths", required=True)
    planning.add_argument("--files", default="")
    planning.add_argument("--commands", default="")
    planning.add_argument("--directory", default=".", help="where the commands run, from the workspace")
    planning.add_argument("--container", default="")
    planning.add_argument("--slot", default="")
    planning.add_argument("--suffix", default="")
    planning.add_argument("--restore-prefix", choices=["true", "false"], default="false")
    planning.add_argument("--save", default="default-branch")
    planning.add_argument("--default-branch", default="")
    for name in ("check", "seal"):
        step = commands.add_parser(name)
        step.add_argument("--paths", required=True, help="the paths plan printed")
        step.add_argument("--ingredients", required=True)
    args = parser.parse_args(argv)
    outputs: list[str] = []
    try:
        if args.command == "plan":
            outputs = plan(args, os.environ)
        else:
            paths = [Path(line) for line in args.paths.splitlines() if line]
            ingredients = json.loads(args.ingredients)
            if args.command == "check":
                kept = check(paths, ingredients)
                if not kept:
                    print("::warning::the restored cache was not made from this key's ingredients; deleted")
                outputs = [f"kept={'true' if kept else 'false'}"]
            else:
                reason = seal(paths, ingredients)
                if reason:
                    print(f"::warning::the cache is not saved: {reason}")
                outputs = [f"save={'false' if reason else 'true'}"]
    except ValueError as error:
        print(f"::error::cache: {error}", file=sys.stderr)
        return 1
    with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as handle:
        handle.writelines(f"{line}\n" for line in outputs)
    return 0


if __name__ == "__main__":
    sys.exit(main())
