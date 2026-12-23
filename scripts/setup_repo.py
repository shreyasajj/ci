"""Set up a repository for the shared CI: merge settings, security, ruleset and app secrets.

Without --apply it only prints the `gh` commands it would run. Either way it first makes
read-only lookups: the repository's visibility and default branch, and its rulesets (to choose
between create and update, and to warn about other rulesets on the default branch, which it never
deletes). Secret values are passed to `gh secret set` on stdin and are never printed.
"""

import argparse
import fnmatch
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
# Actions/Dependabot variable name -> (environment variable, whether it names a file holding the value)
APP_SETTINGS = {
    "CI_APP_ID": ("CI_APP_ID", False),
    "CI_APP_PRIVATE_KEY": ("CI_APP_PRIVATE_KEY_FILE", True),
}
DEFAULT_SETUP = "code-scanning/default-setup"
# --codeql value -> default setup state
CODEQL_STATES = {"default": "configured", "advanced": "not-configured"}
_REPO = re.compile(r"[\w.-]+/[\w.-]+")


def _read(cmd: list[str]) -> str:
    """Run a read-only command and return its stdout."""
    return subprocess.run(cmd, check=True, capture_output=True, text=True).stdout


def _run(cmd: list[str], stdin: str | None) -> None:
    """Run a command that changes the repository."""
    subprocess.run(cmd, check=True, capture_output=True, text=True, input=stdin)


def repo_info(repo: str) -> tuple[bool, str]:
    """Return whether `repo` is private, and its default branch."""
    out = _read(["gh", "api", f"repos/{repo}", "--jq", r'"\(.private)\t\(.default_branch)"'])
    private, _, branch = out.strip().partition("\t")
    return private == "true", branch


def list_rulesets(repo: str) -> list[dict]:
    """Return the summaries of every ruleset that applies to `repo`."""
    out = _read(["gh", "api", f"repos/{repo}/rulesets", "--paginate", "--jq", ".[]"])
    return [json.loads(line) for line in out.splitlines() if line.strip()]


def get_ruleset(repo: str, ruleset_id: int) -> dict:
    return json.loads(_read(["gh", "api", f"repos/{repo}/rulesets/{ruleset_id}"]))


def _targets_default(ruleset: dict, default_branch: str | None) -> bool:
    ref = (ruleset.get("conditions") or {}).get("ref_name") or {}

    def matches(patterns: list[str]) -> bool:
        return any(
            pattern in ("~ALL", "~DEFAULT_BRANCH")
            or (default_branch is not None and fnmatch.fnmatchcase(f"refs/heads/{default_branch}", pattern))
            for pattern in patterns
        )

    return matches(ref.get("include", [])) and not matches(ref.get("exclude", []))


def _required_checks(ruleset: dict) -> list[str]:
    return [
        check["context"]
        for rule in ruleset.get("rules", [])
        if rule["type"] == "required_status_checks"
        for check in rule["parameters"]["required_status_checks"]
    ]


def _warn_other_ruleset(repo: str, summary: dict, detail: dict) -> None:
    checks = ", ".join(_required_checks(detail)) or "none"
    text = (
        f"warning: ruleset {summary['name']!r} (id {summary['id']}) also applies to the default branch"
        f" (required checks: {checks}); "
    )
    if summary.get("source_type", "Repository") == "Repository":
        text += f"remove it with: gh api -X DELETE repos/{repo}/rulesets/{summary['id']}"
    else:
        text += f"it comes from {summary['source_type']} {summary.get('source')}; remove or adjust it there"
    print(text, file=sys.stderr)


def _ruleset_command(repo: str, default_branch: str | None) -> list[str]:
    """Create or update our ruleset, warning about other active rulesets on the default branch."""
    name = json.loads(RULESET.read_text())["name"]
    existing = None
    for summary in list_rulesets(repo):
        if summary["name"] == name:
            existing = summary["id"]
        elif summary.get("target") == "branch" and summary.get("enforcement") == "active":
            detail = get_ruleset(repo, summary["id"])
            if _targets_default(detail, default_branch):
                _warn_other_ruleset(repo, summary, detail)
    if existing is None:
        target = ["-X", "POST", f"repos/{repo}/rulesets"]
    else:
        target = ["-X", "PUT", f"repos/{repo}/rulesets/{existing}"]
    return ["gh", "api", *target, "--input", str(RULESET)]


def _app_setting_commands(repo: str, env: Mapping[str, str]) -> list[list[str]]:
    cmds = []
    for name, (var, is_file) in APP_SETTINGS.items():
        value = env.get(var, "")
        if not value:
            print(f"warning: {var} is not set; skipping the {name} secret", file=sys.stderr)
            continue
        if is_file and not Path(value).is_file():
            raise ValueError(f"{var} names {value}, which is not a file")
        cmds += [["gh", "secret", "set", name, "--app", app, "--repo", repo] for app in APPS]
    return cmds


def plan(
    repo: str,
    private: bool,
    env: Mapping[str, str],
    default_branch: str | None = None,
    codeql: str = "advanced",
) -> list[list[str]]:
    """Return the commands that set `repo` up, CodeQL default setup last.

    `codeql` "advanced" turns CodeQL default setup off, for a repository that runs the CodeQL
    workflow (default setup would disable that workflow and block its uploads); "default" turns it
    on, for a repository without that workflow. Private repositories skip secret scanning, CodeQL
    default setup and the ruleset, which need GitHub Pro or Advanced Security there.
    """
    settings = ["gh", "api", "-X", "PATCH", f"repos/{repo}"]
    settings += ["-F", "allow_auto_merge=true", "-F", "delete_branch_on_merge=true"]
    if not private:
        for feature in ("secret_scanning", "secret_scanning_push_protection"):
            settings += ["-f", f"security_and_analysis[{feature}][status]=enabled"]
    if private:
        return [settings, *_app_setting_commands(repo, env)]
    ruleset = _ruleset_command(repo, default_branch)
    state = f"state={CODEQL_STATES[codeql]}"
    default_setup = ["gh", "api", "-X", "PATCH", f"repos/{repo}/{DEFAULT_SETUP}", "-f", state]
    return [settings, ruleset, *_app_setting_commands(repo, env), default_setup]


def stdin_for(cmd: list[str], env: Mapping[str, str]) -> str | None:
    """Return the secret value a `gh secret set` command reads on stdin, else None."""
    if cmd[:3] != ["gh", "secret", "set"]:
        return None
    var, is_file = APP_SETTINGS[cmd[3]]
    return Path(env[var]).read_text() if is_file else env[var]


def _describe(cmd: list[str]) -> str:
    text = shlex.join(cmd)
    if cmd[:3] == ["gh", "secret", "set"]:
        text += f"  (value from {APP_SETTINGS[cmd[3]][0]} on stdin)"
    return text


def _detail(exc: Exception) -> str:
    return getattr(exc, "stderr", None) or str(exc)


def _repo(value: str) -> str:
    if not _REPO.fullmatch(value):
        raise argparse.ArgumentTypeError(f"expected OWNER/REPO, got {value!r}")
    return value


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("repo", type=_repo, help="OWNER/REPO")
    parser.add_argument("--apply", action="store_true", help="run the commands instead of printing them")
    parser.add_argument("--private", action="store_true", help="skip features that need GitHub Pro")
    parser.add_argument(
        "--codeql",
        choices=sorted(CODEQL_STATES),
        default="advanced",
        help="advanced (the default): turn CodeQL default setup off, for a repository with the CodeQL"
        " workflow; default: turn it on, for a repository without one",
    )
    args = parser.parse_args(argv)
    env = dict(os.environ)
    try:
        private, default_branch = repo_info(args.repo)
        if args.private and not private:
            print(
                f"error: --private was given but {args.repo} is public; not skipping its protection",
                file=sys.stderr,
            )
            return 2
        cmds = plan(args.repo, private, env, default_branch, args.codeql)
    except (ValueError, OSError, subprocess.CalledProcessError) as exc:
        print(f"error: {_detail(exc)}", file=sys.stderr)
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
        except OSError as exc:
            print(f"error: {_describe(cmd)}: {exc}", file=sys.stderr)
            return 2
        except subprocess.CalledProcessError as exc:
            if cmd[4].endswith(DEFAULT_SETUP):
                # GitHub answers 403 (archived, or no Advanced Security), 409 (another default
                # setup change is being validated) or 422 (the repository is not in the required
                # state, e.g. no language default setup supports).
                done = "enabled" if cmd[-1] == "state=configured" else "turned off"
                print(f"warning: CodeQL default setup was not {done}: {exc.stderr}", file=sys.stderr)
                continue
            print(f"error: {_describe(cmd)} failed: {exc.stderr}", file=sys.stderr)
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
