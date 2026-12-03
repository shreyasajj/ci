"""Set up a repository for the shared CI: merge settings, security, ruleset and app secrets.

Without --apply it only prints the `gh` commands it would run. The one call it makes either
way is a read-only lookup of the repository's rulesets, to choose between create and update.
Secret values are passed to `gh secret set` on stdin and are never printed.
"""

import argparse
import json
import os
import re
import shlex
import subprocess
import sys
from collections.abc import Mapping
from pathlib import Path

RULESET = Path(__file__).resolve().parent.parent / "templates" / "ruleset.json"
APPS = ("actions", "dependabot")
# secret name -> (environment variable, whether the variable names a file holding the value)
SECRETS = {
    "CI_APP_ID": ("CI_APP_ID", False),
    "CI_APP_PRIVATE_KEY": ("CI_APP_PRIVATE_KEY_FILE", True),
}
_REPO = re.compile(r"[\w.-]+/[\w.-]+")


def _read(cmd: list[str]) -> str:
    """Run a read-only command and return its stdout."""
    return subprocess.run(cmd, check=True, capture_output=True, text=True).stdout


def _run(cmd: list[str], stdin: str | None) -> None:
    """Run a command that changes the repository."""
    subprocess.run(cmd, check=True, capture_output=True, text=True, input=stdin)


def find_ruleset(repo: str, name: str) -> int | None:
    """Return the id of the repository ruleset called `name`, if there is one."""
    out = _read(["gh", "api", f"repos/{repo}/rulesets", "--paginate", "--jq", r'.[] | "\(.id)\t\(.name)"'])
    for line in out.splitlines():
        ruleset_id, _, found = line.partition("\t")
        if found == name:
            return int(ruleset_id)
    return None


def _secret_commands(repo: str, env: Mapping[str, str]) -> list[list[str]]:
    cmds = []
    for secret, (var, is_file) in SECRETS.items():
        value = env.get(var, "")
        if not value:
            print(f"warning: {var} is not set; skipping the {secret} secret", file=sys.stderr)
            continue
        if is_file and not Path(value).is_file():
            raise ValueError(f"{var} names {value}, which is not a file")
        cmds += [["gh", "secret", "set", secret, "--app", app, "--repo", repo] for app in APPS]
    return cmds


def plan(repo: str, private: bool, env: Mapping[str, str]) -> list[list[str]]:
    """Return the commands that set `repo` up.

    Private repositories skip secret scanning, CodeQL default setup and the ruleset, which
    need GitHub Pro or Advanced Security there.
    """
    settings = ["gh", "api", "-X", "PATCH", f"repos/{repo}"]
    settings += ["-F", "allow_auto_merge=true", "-F", "delete_branch_on_merge=true"]
    if not private:
        for feature in ("secret_scanning", "secret_scanning_push_protection"):
            settings += ["-f", f"security_and_analysis[{feature}][status]=enabled"]
    cmds = [settings]
    if not private:
        default_setup = f"repos/{repo}/code-scanning/default-setup"
        cmds.append(["gh", "api", "-X", "PATCH", default_setup, "-f", "state=configured"])
        name = json.loads(RULESET.read_text())["name"]
        existing = find_ruleset(repo, name)
        if existing is None:
            target = ["-X", "POST", f"repos/{repo}/rulesets"]
        else:
            target = ["-X", "PUT", f"repos/{repo}/rulesets/{existing}"]
        cmds.append(["gh", "api", *target, "--input", str(RULESET)])
    return cmds + _secret_commands(repo, env)


def stdin_for(cmd: list[str], env: Mapping[str, str]) -> str | None:
    """Return the secret value a `gh secret set` command reads on stdin, else None."""
    if cmd[:3] != ["gh", "secret", "set"]:
        return None
    var, is_file = SECRETS[cmd[3]]
    return Path(env[var]).read_text() if is_file else env[var]


def _describe(cmd: list[str]) -> str:
    text = shlex.join(cmd)
    if cmd[:3] == ["gh", "secret", "set"]:
        text += f"  (value from {SECRETS[cmd[3]][0]} on stdin)"
    return text


def _repo(value: str) -> str:
    if not _REPO.fullmatch(value):
        raise argparse.ArgumentTypeError(f"expected OWNER/REPO, got {value!r}")
    return value


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("repo", type=_repo, help="OWNER/REPO")
    parser.add_argument("--apply", action="store_true", help="run the commands instead of printing them")
    parser.add_argument("--private", action="store_true", help="skip features that need GitHub Pro")
    args = parser.parse_args(argv)
    env = dict(os.environ)
    try:
        cmds = plan(args.repo, args.private, env)
    except (ValueError, subprocess.CalledProcessError) as exc:
        detail = getattr(exc, "stderr", None) or exc
        print(f"error: {detail}", file=sys.stderr)
        return 2
    if not args.apply:
        for cmd in cmds:
            print(_describe(cmd))
        print("dry run: nothing was changed; rerun with --apply to make these changes")
        return 0
    for cmd in cmds:
        print(f"running: {_describe(cmd)}")
        try:
            _run(cmd, stdin_for(cmd, env))
        except subprocess.CalledProcessError as exc:
            print(f"error: {_describe(cmd)} failed: {exc.stderr}", file=sys.stderr)
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
