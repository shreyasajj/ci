import json
import runpy
import subprocess
import sys

import pytest
import setup_repo as sr

REPO = "octo/demo"
DEFAULT_SETUP = [
    "gh",
    "api",
    "-X",
    "PATCH",
    f"repos/{REPO}/code-scanning/default-setup",
    "-f",
    "state=configured",
]
NOT_CONFIGURED = [*DEFAULT_SETUP[:-1], "state=not-configured"]
PROTECT_MAIN = {
    "id": 27006621,
    "name": "Protect main",
    "target": "branch",
    "enforcement": "active",
    "source_type": "Repository",
    "source": REPO,
    "conditions": {"ref_name": {"include": ["~DEFAULT_BRANCH"], "exclude": []}},
    "rules": [
        {"type": "deletion"},
        {
            "type": "required_status_checks",
            "parameters": {
                "strict_required_status_checks_policy": True,
                "required_status_checks": [{"context": "CI passed"}],
            },
        },
    ],
}


def summary(ruleset):
    """The rulesets list returns summaries without conditions or rules."""
    return {k: v for k, v in ruleset.items() if k not in ("conditions", "rules")}


class FakeGitHub:
    """Answers the read-only `gh api` GETs the script makes."""

    def __init__(self, private=False, branch="main", rulesets=()):
        self.private = private
        self.branch = branch
        self.rulesets = list(rulesets)
        self.calls = []

    def __call__(self, cmd):
        self.calls.append(cmd)
        assert cmd[:2] == ["gh", "api"] and "-X" not in cmd, cmd
        path = cmd[2]
        if path == f"repos/{REPO}":
            return f"{str(self.private).lower()}\t{self.branch}\n"
        if path == f"repos/{REPO}/rulesets":
            return "".join(json.dumps(summary(r)) + "\n" for r in self.rulesets)
        ruleset_id = int(path.rsplit("/", 1)[1])
        return json.dumps(next(r for r in self.rulesets if r["id"] == ruleset_id))


@pytest.fixture
def github(monkeypatch):
    fake = FakeGitHub()
    monkeypatch.setattr(sr, "_read", fake)
    return fake


@pytest.fixture
def key_file(tmp_path):
    path = tmp_path / "app.pem"
    path.write_text("-----BEGIN KEY-----\nsecret-key\n-----END KEY-----\n")
    return path


@pytest.fixture
def env(key_file):
    return {"CI_APP_ID": "12345", "CI_APP_PRIVATE_KEY_FILE": str(key_file)}


@pytest.fixture
def runner(monkeypatch):
    calls = []

    def fake_run(cmd, stdin):
        calls.append((cmd, stdin))

    monkeypatch.setattr(sr, "_run", fake_run)
    return calls


def use_env(monkeypatch, env):
    for name in ("CI_APP_ID", "CI_APP_PRIVATE_KEY_FILE"):
        monkeypatch.delenv(name, raising=False)
    for name, value in env.items():
        monkeypatch.setenv(name, value)


def secret_cmds(cmds):
    return [c for c in cmds if c[:3] == ["gh", "secret", "set"]]


def test_public_plan_has_all_steps(env, github):
    cmds = sr.plan(REPO, private=False, env=env, default_branch="main")
    repo_patch, ruleset, *secrets, default_setup = cmds
    assert repo_patch[:5] == ["gh", "api", "-X", "PATCH", f"repos/{REPO}"]
    assert "allow_auto_merge=true" in repo_patch
    assert "delete_branch_on_merge=true" in repo_patch
    assert "security_and_analysis[secret_scanning][status]=enabled" in repo_patch
    assert "security_and_analysis[secret_scanning_push_protection][status]=enabled" in repo_patch
    assert ruleset == ["gh", "api", "-X", "POST", f"repos/{REPO}/rulesets", "--input", str(sr.RULESET)]
    assert len(secrets) == 4 and secrets == secret_cmds(cmds)
    assert default_setup == NOT_CONFIGURED


def test_existing_ruleset_is_updated(env, github):
    github.rulesets = [dict(PROTECT_MAIN, id=77, name="default branch")]
    ruleset = sr.plan(REPO, private=False, env=env)[1]
    assert ruleset[:5] == ["gh", "api", "-X", "PUT", f"repos/{REPO}/rulesets/77"]
    assert github.calls[0][:4] == ["gh", "api", f"repos/{REPO}/rulesets", "--paginate"]
    assert len(github.calls) == 1  # our own ruleset needs no detail lookup


def test_other_default_branch_ruleset_is_warned_about_not_deleted(env, github, capsys):
    github.rulesets = [PROTECT_MAIN]
    cmds = sr.plan(REPO, private=False, env=env, default_branch="main")
    assert not any("DELETE" in cmd for cmd in cmds)
    assert github.calls[-1] == ["gh", "api", f"repos/{REPO}/rulesets/27006621"]
    err = capsys.readouterr().err
    assert "warning: ruleset 'Protect main' (id 27006621) also applies to the default branch" in err
    assert "required checks: CI passed" in err
    assert f"gh api -X DELETE repos/{REPO}/rulesets/27006621" in err


def test_organization_ruleset_is_warned_about_without_delete(env, github, capsys):
    org = dict(PROTECT_MAIN, id=5, source_type="Organization", source="octo", rules=[])
    org["conditions"] = {"ref_name": {"include": ["refs/heads/ma*"], "exclude": []}}
    github.rulesets = [org]
    sr.plan(REPO, private=False, env=env, default_branch="main")
    err = capsys.readouterr().err
    assert "(id 5) also applies to the default branch (required checks: none)" in err
    assert "it comes from Organization octo" in err
    assert "DELETE" not in err


@pytest.mark.parametrize(
    ("change", "default_branch"),
    [
        ({"enforcement": "evaluate"}, "main"),
        ({"enforcement": "disabled"}, "main"),
        ({"target": "tag"}, "main"),
        ({"conditions": {"ref_name": {"include": ["refs/heads/release/*"], "exclude": []}}}, "main"),
        ({"conditions": {"ref_name": {"include": ["refs/heads/main"], "exclude": []}}}, None),
        ({"conditions": {"ref_name": {"include": ["~ALL"], "exclude": ["~DEFAULT_BRANCH"]}}}, "main"),
        ({"conditions": None}, "main"),
    ],
)
def test_rulesets_not_on_the_default_branch_are_ignored(env, github, capsys, change, default_branch):
    github.rulesets = [dict(PROTECT_MAIN, **change)]
    sr.plan(REPO, private=False, env=env, default_branch=default_branch)
    assert "Protect main" not in capsys.readouterr().err


def test_ruleset_template_shape():
    data = json.loads(sr.RULESET.read_text())
    assert data["name"] == "default branch"
    assert data["target"] == "branch"
    assert data["enforcement"] == "active"
    assert data["conditions"] == {"ref_name": {"include": ["~DEFAULT_BRANCH"], "exclude": []}}
    assert data["bypass_actors"] == [{"actor_id": 5, "actor_type": "RepositoryRole", "bypass_mode": "always"}]
    rules = {r["type"]: r.get("parameters") for r in data["rules"]}
    assert set(rules) == {
        "deletion",
        "non_fast_forward",
        "pull_request",
        "required_status_checks",
        "code_scanning",
    }
    assert rules["pull_request"]["required_approving_review_count"] == 0
    checks = rules["required_status_checks"]
    assert checks["strict_required_status_checks_policy"] is True
    # 15368 is the GitHub Actions app: only a check run from Actions satisfies the rule.
    assert checks["required_status_checks"] == [{"context": "report / CI passed", "integration_id": 15368}]
    # "all" covers every level: security alerts from low to critical, other alerts from note to error.
    assert rules["code_scanning"]["code_scanning_tools"] == [
        {"tool": "CodeQL", "security_alerts_threshold": "all", "alerts_threshold": "all"}
    ]


def test_private_plan_skips_paid_features(env, github):
    cmds = sr.plan(REPO, private=True, env=env)
    assert github.calls == []  # private repos have no rulesets to look up
    repo_patch, *secrets = cmds
    assert repo_patch == [
        "gh",
        "api",
        "-X",
        "PATCH",
        f"repos/{REPO}",
        "-F",
        "allow_auto_merge=true",
        "-F",
        "delete_branch_on_merge=true",
    ]
    assert secrets == secret_cmds(cmds) and len(secrets) == 4


def test_secrets_set_for_actions_and_dependabot(env, key_file, github):
    secrets = secret_cmds(sr.plan(REPO, private=False, env=env))
    assert sorted((c[3], c[5]) for c in secrets) == [
        ("CI_APP_ID", "actions"),
        ("CI_APP_ID", "dependabot"),
        ("CI_APP_PRIVATE_KEY", "actions"),
        ("CI_APP_PRIVATE_KEY", "dependabot"),
    ]
    for cmd in secrets:
        assert cmd == ["gh", "secret", "set", cmd[3], "--app", cmd[5], "--repo", REPO]
        assert "12345" not in cmd and "secret-key" not in " ".join(cmd)
    by_name = {c[3]: c for c in secrets}
    assert sr.stdin_for(by_name["CI_APP_ID"], env) == "12345"
    assert sr.stdin_for(by_name["CI_APP_PRIVATE_KEY"], env) == key_file.read_text()
    assert sr.stdin_for(["gh", "api", "repos/x"], env) is None


@pytest.mark.parametrize(
    ("env", "missing", "kept"),
    [
        ({}, ["CI_APP_ID", "CI_APP_PRIVATE_KEY_FILE"], set()),
        ({"CI_APP_ID": "", "CI_APP_PRIVATE_KEY_FILE": ""}, ["CI_APP_ID", "CI_APP_PRIVATE_KEY_FILE"], set()),
        ({"CI_APP_ID": "1"}, ["CI_APP_PRIVATE_KEY_FILE"], {"CI_APP_ID"}),
    ],
)
def test_missing_secrets_warn_not_fail(env, missing, kept, github, capsys):
    cmds = sr.plan(REPO, private=False, env=env)
    assert {c[3] for c in secret_cmds(cmds)} == kept
    assert len(cmds) == 3 + 2 * len(kept)
    err = capsys.readouterr().err
    for name in missing:
        assert f"warning: {name} is not set" in err


def test_private_key_file_that_does_not_exist_is_an_error(tmp_path, github):
    env = {"CI_APP_ID": "1", "CI_APP_PRIVATE_KEY_FILE": str(tmp_path / "nope.pem")}
    with pytest.raises(ValueError, match="nope.pem"):
        sr.plan(REPO, private=False, env=env)


def test_dry_run_runs_nothing(env, runner, github, monkeypatch, capsys):
    github.rulesets = [PROTECT_MAIN]
    use_env(monkeypatch, env)
    assert sr.main([REPO]) == 0
    assert runner == []
    assert all("-X" not in cmd for cmd in github.calls)
    captured = capsys.readouterr()
    out = captured.out
    assert f"gh api -X PATCH repos/{REPO} " in out
    assert "gh secret set CI_APP_ID --app actions" in out
    assert "(value from CI_APP_PRIVATE_KEY_FILE on stdin)" in out
    assert "12345" not in out and "secret-key" not in out
    assert "--apply" in out
    assert "Protect main" in captured.err


def test_visibility_is_read_from_the_repository(env, runner, github, monkeypatch, capsys):
    github.private = True
    use_env(monkeypatch, env)
    assert sr.main([REPO]) == 0
    assert "security_and_analysis" not in capsys.readouterr().out
    assert github.calls == [["gh", "api", f"repos/{REPO}", "--jq", r'"\(.private)\t\(.default_branch)"']]


def test_private_flag_on_a_public_repo_is_refused(env, runner, github, monkeypatch, capsys):
    use_env(monkeypatch, env)
    assert sr.main([REPO, "--private", "--apply"]) == 2
    assert runner == []
    assert f"--private was given but {REPO} is public" in capsys.readouterr().err


def test_apply_runs_every_command_with_secret_stdin(env, runner, github, monkeypatch, capsys):
    github.private = True
    use_env(monkeypatch, env)
    assert sr.main([REPO, "--apply", "--private"]) == 0
    assert [c[0][:3] for c in runner] == [["gh", "api", "-X"]] + [["gh", "secret", "set"]] * 4
    stdins = [stdin for cmd, stdin in runner]
    assert stdins[0] is None and stdins.count("12345") == 2
    assert sum(1 for s in stdins if s and "secret-key" in s) == 2
    out = capsys.readouterr().out
    assert "12345" not in out and "secret-key" not in out


def test_apply_orders_ruleset_and_secrets_before_default_setup(env, runner, github, monkeypatch):
    use_env(monkeypatch, env)
    assert sr.main([REPO, "--apply"]) == 0
    cmds = [cmd for cmd, stdin in runner]
    assert cmds[1][4] == f"repos/{REPO}/rulesets"
    assert cmds[-1] == NOT_CONFIGURED and len(cmds) == 7


def test_failed_default_setup_only_warns(env, github, monkeypatch, capsys):
    calls = []

    def run(cmd, stdin):
        calls.append(cmd)
        if cmd == DEFAULT_SETUP:
            raise subprocess.CalledProcessError(1, cmd, stderr="advanced setup is enabled")

    monkeypatch.setattr(sr, "_run", run)
    use_env(monkeypatch, env)
    assert sr.main([REPO, "--codeql", "default", "--apply"]) == 0
    assert calls[-1] == DEFAULT_SETUP
    assert (
        "warning: CodeQL default setup was not enabled: advanced setup is enabled" in capsys.readouterr().err
    )


def test_advanced_codeql_turns_default_setup_off(env, github):
    cmds = sr.plan(REPO, private=False, env=env, default_branch="main", codeql="advanced")
    assert cmds[-1] == NOT_CONFIGURED
    assert DEFAULT_SETUP not in cmds


def test_private_plan_ignores_codeql_mode(env, github):
    cmds = sr.plan(REPO, private=True, env=env, codeql="advanced")
    assert not any("code-scanning" in arg for cmd in cmds for arg in cmd)


def test_codeql_flag_reaches_the_plan(env, runner, github, monkeypatch, capsys):
    use_env(monkeypatch, env)
    assert sr.main([REPO, "--codeql", "default", "--apply"]) == 0
    cmds = [cmd for cmd, stdin in runner]
    assert cmds[-1] == DEFAULT_SETUP


def test_codeql_flag_defaults_to_advanced(env, runner, github, monkeypatch):
    use_env(monkeypatch, env)
    assert sr.main([REPO, "--apply"]) == 0
    cmds = [cmd for cmd, stdin in runner]
    assert cmds[-1] == NOT_CONFIGURED
    assert DEFAULT_SETUP not in cmds


def test_codeql_flag_rejects_other_values(capsys):
    with pytest.raises(SystemExit):
        sr.main([REPO, "--codeql", "both"])
    assert "invalid choice" in capsys.readouterr().err


def test_failed_not_configured_only_warns(env, github, monkeypatch, capsys):
    def run(cmd, stdin):
        if cmd == NOT_CONFIGURED:
            raise subprocess.CalledProcessError(1, cmd, stderr="HTTP 422")

    monkeypatch.setattr(sr, "_run", run)
    use_env(monkeypatch, env)
    assert sr.main([REPO, "--codeql", "advanced", "--apply"]) == 0
    assert "warning: CodeQL default setup was not turned off: HTTP 422" in capsys.readouterr().err


def test_apply_stops_at_first_failure(env, github, monkeypatch, capsys):
    calls = []

    def fail(cmd, stdin):
        calls.append(cmd)
        raise subprocess.CalledProcessError(1, cmd, stderr="HTTP 403")

    monkeypatch.setattr(sr, "_run", fail)
    use_env(monkeypatch, env)
    assert sr.main([REPO, "--apply"]) == 1
    assert len(calls) == 1
    assert "HTTP 403" in capsys.readouterr().err


def test_unreadable_key_file_at_apply_is_a_clean_error(env, key_file, runner, github, monkeypatch, capsys):
    use_env(monkeypatch, env)
    real_plan = sr.plan

    def plan_then_lose_key(*args):
        cmds = real_plan(*args)
        key_file.unlink()
        return cmds

    monkeypatch.setattr(sr, "plan", plan_then_lose_key)
    assert sr.main([REPO, "--apply"]) == 2
    err = capsys.readouterr().err
    assert err.startswith("error: gh secret set CI_APP_PRIVATE_KEY") and "app.pem" in err
    assert NOT_CONFIGURED not in [cmd for cmd, stdin in runner]


def test_missing_gh_is_a_clean_error(env, runner, monkeypatch, capsys):
    def no_gh(cmd):
        raise FileNotFoundError(2, "No such file or directory", "gh")

    monkeypatch.setattr(sr, "_read", no_gh)
    use_env(monkeypatch, env)
    assert sr.main([REPO]) == 2
    assert runner == []
    assert capsys.readouterr().err.startswith("error: [Errno 2] No such file or directory: 'gh'")


def test_main_reports_plan_errors(tmp_path, runner, github, monkeypatch, capsys):
    use_env(monkeypatch, {"CI_APP_PRIVATE_KEY_FILE": str(tmp_path / "x.pem")})
    assert sr.main([REPO, "--apply"]) == 2
    assert runner == []
    assert "x.pem" in capsys.readouterr().err


def test_main_reports_lookup_errors(env, runner, monkeypatch, capsys):
    def fail(cmd):
        raise subprocess.CalledProcessError(1, cmd, stderr="HTTP 404")

    monkeypatch.setattr(sr, "_read", fail)
    use_env(monkeypatch, env)
    assert sr.main([REPO]) == 2
    assert runner == []
    assert "HTTP 404" in capsys.readouterr().err


def test_main_rejects_bad_repo(capsys):
    with pytest.raises(SystemExit) as info:
        sr.main(["not-a-repo"])
    assert info.value.code == 2


def test_runners_call_subprocess(monkeypatch):
    seen = []

    def fake(cmd, **kwargs):
        seen.append((cmd, kwargs))
        return subprocess.CompletedProcess(cmd, 0, stdout="out", stderr="")

    monkeypatch.setattr(sr.subprocess, "run", fake)
    assert sr._read(["gh", "api", "x"]) == "out"
    sr._run(["gh", "secret", "set", "X"], "v")
    assert seen[0][1] == {"check": True, "capture_output": True, "text": True}
    assert seen[1][1] == {"check": True, "capture_output": True, "text": True, "input": "v"}


def test_script_entry_point(monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["setup_repo.py", REPO])
    use_env(monkeypatch, {})
    # The script runs as a fresh module, so fake the subprocess layer: a private repo, read-only GET.
    monkeypatch.setattr(
        sr.subprocess, "run", lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0, "true\tmain\n")
    )
    with pytest.raises(SystemExit) as info:
        runpy.run_path(sr.__file__, run_name="__main__")
    assert info.value.code == 0
    assert f"gh api -X PATCH repos/{REPO}" in capsys.readouterr().out
