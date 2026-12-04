import json
import runpy
import subprocess
import sys

import codeql_fix_prs as fixes
import pytest

REPO = "owner/repo"
BASE = "a" * 40
BRANCH = "security/codeql-7-aaaaaaaaaaaa"
ALERT = {"number": 7, "html_url": "https://github.com/owner/repo/security/code-scanning/7"}


_REASONS = {
    403: "Forbidden",
    404: "Not Found",
    422: "Unprocessable Entity",
    500: "Internal Server Error",
    502: "Bad Gateway",
}


def http_error(code, message=None):
    return subprocess.CalledProcessError(1, ["gh"], stderr=f"gh: {message or _REASONS[code]} (HTTP {code})")


def pr(ref, repo=REPO, state="open", merged=False):
    return {
        "head": {"ref": ref, "repo": {"full_name": repo} if repo else None},
        "state": state,
        "merged_at": "2026-12-01T00:00:00Z" if merged else None,
    }


class FakeApi:
    """Answers the GitHub REST calls `remediate` makes and records every call."""

    def __init__(
        self,
        *,
        status="success",
        autofix_error=None,
        pulls=(),
        issues=(),
        alerts=(ALERT,),
        branch_tip=None,
        branch_error=None,
    ):
        self.calls = []
        self.status = status
        self.autofix_error = autofix_error
        self.pulls = list(pulls)
        self.issues = list(issues)
        self.alerts = list(alerts)
        self.branch_tip = branch_tip
        self.branch_error = branch_error

    def __call__(self, endpoint, method="GET", data=None):
        self.calls.append((endpoint, method, data))
        path = endpoint.split("?")[0]
        if path == f"repos/{REPO}":
            return {"default_branch": "main"}
        if path == f"repos/{REPO}/git/ref/heads/main":
            return {"object": {"sha": BASE}}
        if path.startswith(f"repos/{REPO}/git/ref/heads/security/"):
            if self.branch_tip is None:
                raise self.branch_error or http_error(404)
            return {"object": {"sha": self.branch_tip}}
        if path == f"repos/{REPO}/git/refs":
            self.branch_tip = data["sha"]
            return {}
        if path == f"repos/{REPO}/pulls":
            if method == "POST":
                return {"html_url": "https://github.com/owner/repo/pull/1"}
            if "state=all" in endpoint:
                return self.pulls
            return [row for row in self.pulls if row["state"] == "open"]
        if path == f"repos/{REPO}/issues":
            return {} if method == "POST" else self.issues
        if path == f"repos/{REPO}/code-scanning/alerts":
            return self.alerts
        if path.endswith("/autofix"):
            if self.autofix_error:
                raise self.autofix_error
            return {"status": self.status}
        if path.endswith("/autofix/commits"):
            return {}
        raise AssertionError(f"unexpected call {method} {endpoint}")

    def posts(self, suffix):
        return [
            data for endpoint, method, data in self.calls if method == "POST" and endpoint.endswith(suffix)
        ]


@pytest.fixture
def run(monkeypatch):
    def _run(**kwargs):
        fake = FakeApi(**kwargs)
        monkeypatch.setattr(fixes, "api", fake)
        fixes.remediate(REPO)
        return fake

    return _run


def test_opens_pr_for_successful_fix(run, capsys):
    fake = run()
    assert fake.posts("/git/refs") == [{"ref": f"refs/heads/{BRANCH}", "sha": BASE}]
    assert fake.posts("/autofix/commits") == [
        {"target_ref": f"refs/heads/{BRANCH}", "message": "Fix CodeQL alert #7"}
    ]
    [pr] = fake.posts("/pulls")
    assert pr["head"] == BRANCH
    assert pr["base"] == "main"
    assert pr["title"] == "Fix CodeQL alert #7"
    assert ALERT["html_url"] in pr["body"]
    assert "Created https://github.com/owner/repo/pull/1" in capsys.readouterr().out
    # CI is triggered by the app token's push, never re-dispatched; alerts are never dismissed.
    assert not any("/dispatches" in endpoint for endpoint, _, _ in fake.calls)
    assert all(method in ("GET", "POST") for _, method, _ in fake.calls)


def test_issue_when_autofix_unavailable(run):
    fake = run(autofix_error=http_error(422))
    [issue] = fake.posts("/issues")
    assert issue["title"] == "Security: review CodeQL alert #7"
    assert ALERT["html_url"] in issue["body"]
    assert not fake.posts("/pulls")
    assert not any(method == "PATCH" for _, method, _ in fake.calls)


def test_skips_alert_with_open_pr(run):
    fake = run(pulls=[pr("security/codeql-7-oldbase00000")])
    assert not any(endpoint.endswith("/autofix") for endpoint, _, _ in fake.calls)
    assert not fake.posts("/pulls")


def test_other_alert_pr_does_not_block(run):
    fake = run(pulls=[pr("security/codeql-70-oldbase00000")])
    assert len(fake.posts("/pulls")) == 1


def test_lists_prs_in_every_state(run):
    fake = run()
    assert any(e.startswith(f"repos/{REPO}/pulls?state=all&") for e, _, _ in fake.calls)


def test_closed_unmerged_pr_is_not_recreated(run):
    fake = run(pulls=[pr("security/codeql-7-oldbase00000", state="closed")])
    assert not fake.posts("/pulls")
    assert not fake.posts("/autofix/commits")
    assert not fake.posts("/git/refs")


def test_merged_pr_leaves_alert_alone(run):
    fake = run(pulls=[pr("security/codeql-7-oldbase00000", state="closed", merged=True)])
    assert not any(endpoint.endswith("/autofix") for endpoint, _, _ in fake.calls)
    assert not fake.posts("/pulls")
    assert not fake.posts("/issues")


@pytest.mark.parametrize("fork", ["someone/fork", None])
def test_fork_pr_does_not_suppress_fix(run, fork):
    fake = run(pulls=[pr("security/codeql-7-oldbase00000", repo=fork)])
    assert len(fake.posts("/pulls")) == 1


def test_outdated_fix_waits(run, capsys):
    fake = run(status="outdated")
    assert not fake.posts("/pulls")
    assert not fake.posts("/issues")
    assert "next run" in capsys.readouterr().out


@pytest.mark.parametrize(
    "message",
    [
        "Advanced Security must be enabled for this repository to use code scanning.",
        "Code scanning is not enabled for this repository.",
        "Repository was archived so is read-only.",
    ],
)
def test_forbidden_without_code_scanning_files_issue(run, message):
    fake = run(autofix_error=http_error(403, message))
    assert len(fake.posts("/issues")) == 1


def test_forbidden_for_missing_permission_fails(run):
    with pytest.raises(subprocess.CalledProcessError):
        run(autofix_error=http_error(403, "Resource not accessible by integration"))


@pytest.mark.parametrize("status", ["pending", "generating"])
def test_pending_fix_waits(run, capsys, status):
    fake = run(status=status)
    assert not fake.posts("/pulls")
    assert not fake.posts("/git/refs")
    assert not fake.posts("/autofix/commits")
    assert not fake.posts("/issues")
    assert "next run will collect it" in capsys.readouterr().out


def test_no_duplicate_issue(run):
    fake = run(autofix_error=http_error(422), issues=[{"title": "Security: review CodeQL alert #7"}])
    assert not fake.posts("/issues")


def test_one_issue_per_alert_within_a_run(run):
    fake = run(status="error", alerts=[ALERT, ALERT, {**ALERT, "number": 8}])
    assert [i["title"] for i in fake.posts("/issues")] == [
        "Security: review CodeQL alert #7",
        "Security: review CodeQL alert #8",
    ]


def test_unexpected_autofix_error_propagates(run):
    with pytest.raises(subprocess.CalledProcessError):
        run(autofix_error=http_error(500))


def test_resumes_branch_that_already_has_the_fix(run):
    fake = run(branch_tip="b" * 40)
    assert not fake.posts("/git/refs")
    assert not fake.posts("/autofix/commits")
    assert len(fake.posts("/pulls")) == 1


def test_resumes_empty_branch_by_committing_the_fix(run):
    fake = run(branch_tip=BASE)
    assert not fake.posts("/git/refs")
    assert len(fake.posts("/autofix/commits")) == 1


def test_branch_lookup_error_propagates(run):
    with pytest.raises(subprocess.CalledProcessError):
        run(branch_error=http_error(502))


def test_pages_follows_full_pages(monkeypatch):
    seen = []

    def fake(endpoint):
        seen.append(endpoint)
        return list(range(100)) if len(seen) == 1 else [1]

    monkeypatch.setattr(fixes, "api", fake)
    assert len(list(fixes.pages("repos/o/r/pulls"))) == 101
    assert seen == ["repos/o/r/pulls?per_page=100&page=1", "repos/o/r/pulls?per_page=100&page=2"]
    seen.clear()
    list(fixes.pages("repos/o/r/pulls?state=open"))
    assert seen[0] == "repos/o/r/pulls?state=open&per_page=100&page=1"


class Completed:
    def __init__(self, stdout):
        self.stdout = stdout


def test_api_get(monkeypatch):
    recorded = {}

    def fake_run(command, **kwargs):
        recorded.update(command=command, **kwargs)
        return Completed('{"a": 1}')

    monkeypatch.setattr(subprocess, "run", fake_run)
    assert fixes.api("repos/o/r") == {"a": 1}
    assert recorded["command"] == ["gh", "api", "--method", "GET", "repos/o/r"]
    assert recorded["input"] is None
    assert recorded["check"] is True


def test_api_post_with_body_and_empty_reply(monkeypatch):
    recorded = {}

    def fake_run(command, **kwargs):
        recorded.update(command=command, **kwargs)
        return Completed("  \n")

    monkeypatch.setattr(subprocess, "run", fake_run)
    assert fixes.api("repos/o/r/issues", "POST", {"title": "t"}) is None
    assert recorded["command"] == ["gh", "api", "--method", "POST", "repos/o/r/issues", "--input", "-"]
    assert json.loads(recorded["input"]) == {"title": "t"}


def test_api_failure_reports_endpoint_and_reason(monkeypatch, capsys):
    def fake_run(command, **kwargs):
        raise subprocess.CalledProcessError(1, command, stderr="gh: Not Found (HTTP 404)\n")

    monkeypatch.setattr(subprocess, "run", fake_run)
    with pytest.raises(subprocess.CalledProcessError) as raised:
        fixes.api("repos/o/r/git/ref/heads/x")
    assert "HTTP 404" in raised.value.stderr
    err = capsys.readouterr().err
    assert "GET repos/o/r/git/ref/heads/x" in err
    assert "gh: Not Found (HTTP 404)" in err


def test_main_uses_repo_argument(monkeypatch):
    seen = []
    monkeypatch.setattr(fixes, "remediate", seen.append)
    fixes.main(["--repo", "x/y"])
    assert seen == ["x/y"]


def test_main_defaults_to_github_repository(monkeypatch):
    seen = []
    monkeypatch.setattr(fixes, "remediate", seen.append)
    monkeypatch.setenv("GITHUB_REPOSITORY", "env/repo")
    fixes.main([])
    assert seen == ["env/repo"]


def test_main_requires_a_repo(monkeypatch):
    monkeypatch.delenv("GITHUB_REPOSITORY", raising=False)
    with pytest.raises(SystemExit):
        fixes.main([])


def test_runs_as_script(monkeypatch):
    replies = {
        "repos/o/r": {"default_branch": "main"},
        "repos/o/r/git/ref/heads/main": {"object": {"sha": BASE}},
    }
    calls = []

    def fake_run(command, **kwargs):
        calls.append(command[4])
        return Completed(json.dumps(replies.get(command[4], [])))

    monkeypatch.setattr(subprocess, "run", fake_run)
    monkeypatch.setattr(sys, "argv", ["codeql_fix_prs.py", "--repo", "o/r"])
    runpy.run_path(fixes.__file__, run_name="__main__")
    assert calls[0] == "repos/o/r"
    assert any(call.startswith("repos/o/r/code-scanning/alerts?") for call in calls)
