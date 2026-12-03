import json
import runpy
import subprocess
import sys

import pytest
import setup_repo as sr

REPO = "octo/demo"


@pytest.fixture
def key_file(tmp_path):
    path = tmp_path / "app.pem"
    path.write_text("-----BEGIN KEY-----\nsecret-key\n-----END KEY-----\n")
    return path


@pytest.fixture
def env(key_file):
    return {"CI_APP_ID": "12345", "CI_APP_PRIVATE_KEY_FILE": str(key_file)}


@pytest.fixture
def no_ruleset(monkeypatch):
    monkeypatch.setattr(sr, "find_ruleset", lambda repo, name: None)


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


def test_public_plan_has_all_steps(env, no_ruleset):
    cmds = sr.plan(REPO, private=False, env=env)
    repo_patch, default_setup, ruleset, *secrets = cmds
    assert repo_patch[:5] == ["gh", "api", "-X", "PATCH", f"repos/{REPO}"]
    assert "allow_auto_merge=true" in repo_patch
    assert "delete_branch_on_merge=true" in repo_patch
    assert "security_and_analysis[secret_scanning][status]=enabled" in repo_patch
    assert "security_and_analysis[secret_scanning_push_protection][status]=enabled" in repo_patch
    assert default_setup == [
        "gh",
        "api",
        "-X",
        "PATCH",
        f"repos/{REPO}/code-scanning/default-setup",
        "-f",
        "state=configured",
    ]
    assert ruleset == ["gh", "api", "-X", "POST", f"repos/{REPO}/rulesets", "--input", str(sr.RULESET)]
    assert len(secrets) == 4 and secrets == secret_cmds(cmds)


def test_existing_ruleset_is_updated(env, monkeypatch):
    seen = []

    def find(repo, name):
        seen.append((repo, name))
        return 77

    monkeypatch.setattr(sr, "find_ruleset", find)
    ruleset = sr.plan(REPO, private=False, env=env)[2]
    assert seen == [(REPO, "default branch")]
    assert ruleset[:5] == ["gh", "api", "-X", "PUT", f"repos/{REPO}/rulesets/77"]


def test_ruleset_template_shape():
    data = json.loads(sr.RULESET.read_text())
    assert data["name"] == "default branch"
    assert data["target"] == "branch"
    assert data["enforcement"] == "active"
    assert data["conditions"] == {"ref_name": {"include": ["~DEFAULT_BRANCH"], "exclude": []}}
    assert data["bypass_actors"] == [{"actor_id": 5, "actor_type": "RepositoryRole", "bypass_mode": "always"}]
    rules = {r["type"]: r.get("parameters") for r in data["rules"]}
    assert set(rules) == {"deletion", "non_fast_forward", "pull_request", "required_status_checks"}
    assert rules["pull_request"]["required_approving_review_count"] == 0
    checks = rules["required_status_checks"]
    assert checks["strict_required_status_checks_policy"] is True
    assert checks["required_status_checks"] == [{"context": "report / CI passed"}]


def test_private_plan_skips_paid_features(env, monkeypatch):
    def find(repo, name):
        raise AssertionError("private repos have no rulesets to look up")

    monkeypatch.setattr(sr, "find_ruleset", find)
    cmds = sr.plan(REPO, private=True, env=env)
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
    assert not any("security_and_analysis" in part for part in repo_patch)
    assert secrets == secret_cmds(cmds) and len(secrets) == 4


def test_secrets_set_for_actions_and_dependabot(env, key_file, no_ruleset):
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
def test_missing_secrets_warn_not_fail(env, missing, kept, no_ruleset, capsys):
    cmds = sr.plan(REPO, private=False, env=env)
    assert {c[3] for c in secret_cmds(cmds)} == kept
    assert len(cmds) == 3 + 2 * len(kept)
    err = capsys.readouterr().err
    for name in missing:
        assert f"warning: {name} is not set" in err


def test_private_key_file_that_does_not_exist_is_an_error(tmp_path, no_ruleset):
    env = {"CI_APP_ID": "1", "CI_APP_PRIVATE_KEY_FILE": str(tmp_path / "nope.pem")}
    with pytest.raises(ValueError, match="nope.pem"):
        sr.plan(REPO, private=False, env=env)


def test_dry_run_runs_nothing(env, runner, no_ruleset, monkeypatch, capsys):
    use_env(monkeypatch, env)
    assert sr.main([REPO]) == 0
    assert runner == []
    out = capsys.readouterr().out
    assert f"gh api -X PATCH repos/{REPO} " in out
    assert "gh secret set CI_APP_ID --app actions" in out
    assert "(value from CI_APP_PRIVATE_KEY_FILE on stdin)" in out
    assert "12345" not in out and "secret-key" not in out
    assert "--apply" in out


def test_apply_runs_every_command_with_secret_stdin(env, runner, no_ruleset, monkeypatch, capsys):
    use_env(monkeypatch, env)
    assert sr.main([REPO, "--apply", "--private"]) == 0
    assert [c[0][:3] for c in runner] == [["gh", "api", "-X"]] + [["gh", "secret", "set"]] * 4
    stdins = [stdin for cmd, stdin in runner]
    assert stdins[0] is None and stdins.count("12345") == 2
    assert sum(1 for s in stdins if s and "secret-key" in s) == 2
    out = capsys.readouterr().out
    assert "12345" not in out and "secret-key" not in out


def test_apply_stops_at_first_failure(env, no_ruleset, monkeypatch, capsys):
    calls = []

    def fail(cmd, stdin):
        calls.append(cmd)
        raise subprocess.CalledProcessError(1, cmd, stderr="HTTP 403")

    monkeypatch.setattr(sr, "_run", fail)
    use_env(monkeypatch, env)
    assert sr.main([REPO, "--apply"]) == 1
    assert len(calls) == 1
    assert "HTTP 403" in capsys.readouterr().err


def test_main_reports_plan_errors(tmp_path, runner, no_ruleset, monkeypatch, capsys):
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


def test_find_ruleset_matches_name(monkeypatch):
    calls = []

    def read(cmd):
        calls.append(cmd)
        return "3\tother\n9\tdefault branch\n"

    monkeypatch.setattr(sr, "_read", read)
    assert sr.find_ruleset(REPO, "default branch") == 9
    assert sr.find_ruleset(REPO, "missing") is None
    assert calls[0][:4] == ["gh", "api", f"repos/{REPO}/rulesets", "--paginate"]
    assert "-X" not in calls[0]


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
    monkeypatch.setattr(sys, "argv", ["setup_repo.py", REPO, "--private"])
    use_env(monkeypatch, {})
    with pytest.raises(SystemExit) as info:
        runpy.run_path(sr.__file__, run_name="__main__")
    assert info.value.code == 0
    assert f"gh api -X PATCH repos/{REPO}" in capsys.readouterr().out
