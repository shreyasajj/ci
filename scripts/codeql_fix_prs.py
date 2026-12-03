"""Open fix PRs for default-branch CodeQL alerts using GitHub's Copilot Autofix API.

Each alert with a generated fix gets one PR on `security/codeql-<n>-<sha12>`; alerts Autofix cannot
fix become issues. Never checks out or executes generated fixes, never dismisses alerts. Run with a
GitHub App token in GH_TOKEN: pushes made with it trigger CI on the fix branch by themselves.
"""

import argparse
import json
import os
import subprocess
from collections.abc import Iterator
from typing import Any

# HTTP statuses for which Autofix will not produce a patch for this alert.
_NO_FIX = (400, 403, 404, 422)


def api(endpoint: str, method: str = "GET", data: Any = None) -> Any:
    command = ["gh", "api", "--method", method, endpoint]
    if data is not None:
        command += ["--input", "-"]
    result = subprocess.run(
        command,
        input=json.dumps(data) if data is not None else None,
        text=True,
        capture_output=True,
        check=True,
    )
    return json.loads(result.stdout) if result.stdout.strip() else None


def pages(endpoint: str) -> Iterator[Any]:
    page = 1
    while True:
        rows = api(f"{endpoint}{'&' if '?' in endpoint else '?'}per_page=100&page={page}")
        yield from rows
        if len(rows) < 100:
            return
        page += 1


def issue_for_alert(repo: str, alert: dict, existing: set[str]) -> None:
    title = f"Security: review CodeQL alert #{alert['number']}"
    if title in existing:
        return
    api(
        f"repos/{repo}/issues",
        "POST",
        {
            "title": title,
            "body": f"CodeQL alert: {alert['html_url']}\n\nGitHub Autofix could not generate a patch. "
            "A manual fix and a pull request are required. "
            "The alert remains open; this workflow does not dismiss it.",
        },
    )
    existing.add(title)


def remediate(repo: str) -> None:
    default = api(f"repos/{repo}")["default_branch"]
    base = api(f"repos/{repo}/git/ref/heads/{default}")["object"]["sha"]
    pulls = list(pages(f"repos/{repo}/pulls?state=open"))
    issues = {row["title"] for row in pages(f"repos/{repo}/issues?state=all")}
    for alert in pages(f"repos/{repo}/code-scanning/alerts?state=open&tool_name=CodeQL"):
        number = alert["number"]
        branch = f"security/codeql-{number}-{base[:12]}"
        # One active fix PR per alert, even if the default branch advanced since it opened.
        if any(pr["head"]["ref"].startswith(f"security/codeql-{number}-") for pr in pulls):
            continue
        endpoint = f"repos/{repo}/code-scanning/alerts/{number}/autofix"
        try:
            fix = api(endpoint, "POST")
        except subprocess.CalledProcessError as error:
            if any(f"HTTP {code}" in error.stderr for code in _NO_FIX):
                issue_for_alert(repo, alert, issues)
                continue
            raise
        if fix["status"] in ("pending", "generating"):
            print(f"Autofix for alert #{number} is generating; next run will collect it.")
            continue
        if fix["status"] != "success":
            issue_for_alert(repo, alert, issues)
            continue
        # Resume an existing branch after a partial run rather than failing forever.
        try:
            api(f"repos/{repo}/git/ref/heads/{branch}")
        except subprocess.CalledProcessError as error:
            if "HTTP 404" not in error.stderr:
                raise
            api(f"repos/{repo}/git/refs", "POST", {"ref": f"refs/heads/{branch}", "sha": base})
        tip = api(f"repos/{repo}/git/ref/heads/{branch}")["object"]["sha"]
        if tip == base:
            api(
                endpoint + "/commits",
                "POST",
                {"target_ref": f"refs/heads/{branch}", "message": f"Fix CodeQL alert #{number}"},
            )
        pr = api(
            f"repos/{repo}/pulls",
            "POST",
            {
                "title": f"Fix CodeQL alert #{number}",
                "head": branch,
                "base": default,
                "body": f"GitHub Autofix patch for {alert['html_url']}.\n\n"
                "Review the generated patch and passing CI/CodeQL results before merging. "
                "The workflow does not dismiss alerts or bypass branch protection.",
            },
        )
        print(f"Created {pr['html_url']}")


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", default=os.environ.get("GITHUB_REPOSITORY"), help="owner/name")
    args = parser.parse_args(argv)
    if not args.repo:
        parser.error("--repo or GITHUB_REPOSITORY is required")
    remediate(args.repo)


if __name__ == "__main__":
    main()
