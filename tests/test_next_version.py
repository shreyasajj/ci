import os
import subprocess
import sys
from pathlib import Path

import pytest
from next_version import Commit, bump, next_version, notes, parse_tag

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "next_version.py"


def c(subject, body="", sha="abcdef1234567"):
    return Commit(sha=sha, subject=subject, body=body)


def test_parse_tag_ignores_prerelease_and_non_semver():
    assert parse_tag("v1.2.3") == (1, 2, 3)
    assert parse_tag("v1.2.0-rc1") is None
    assert parse_tag("build-12") is None
    assert parse_tag("1.2.3") is None
    assert parse_tag("v1.2") is None


@pytest.mark.parametrize(
    ("subject", "body", "expected"),
    [
        ("feat: add x", "", "minor"),
        ("feat(ui)!: add x", "", "major"),
        ("fix(x)!: y", "", "major"),
        ("fix: y", "", "patch"),
        ("Bump foo from 1 to 2", "", "patch"),
        ("chore: tidy", "", "patch"),
        ("chore: tidy", "text\nBREAKING CHANGE: x", "major"),
    ],
)
def test_bump_rules(subject, body, expected):
    assert bump([c(subject, body)]) == expected


def test_highest_bump_wins():
    assert bump([c("fix: a"), c("feat: b"), c("chore: c")]) == "minor"
    assert bump([c("feat: b"), c("fix!: a")]) == "major"


def test_no_tags_uses_initial_unbumped():
    assert next_version(None, [c("feat!: x")], (0, 1, 0)) == (0, 1, 0)


def test_only_build_tags_uses_initial():
    latest = max((v for v in map(parse_tag, ["build-12", "v1.0.0-rc1"]) if v), default=None)
    assert next_version(latest, [c("fix: x")], (0, 1, 0)) == (0, 1, 0)


def test_head_already_tagged_releases_nothing():
    assert next_version((1, 0, 37), [], (0, 1, 0)) is None


def test_next_version_bumps():
    assert next_version((1, 0, 37), [c("feat: x")], (0, 1, 0)) == (1, 1, 0)
    assert next_version((1, 0, 37), [c("fix: x")], (0, 1, 0)) == (1, 0, 38)
    assert next_version((1, 4, 2), [c("feat!: x")], (0, 1, 0)) == (2, 0, 0)


def test_notes_sections():
    text = notes(
        [
            c("feat!: big", sha="1111111aaa"),
            c("feat: new", sha="2222222aaa"),
            c("fix: bug", sha="3333333aaa"),
            c("Bump foo", sha="4444444aaa"),
        ]
    )
    assert text.index("### Breaking changes") < text.index("### Features")
    assert text.index("### Features") < text.index("### Fixes") < text.index("### Other")
    assert "- feat!: big (1111111)" in text
    assert "- Bump foo (4444444)" in text
    assert "### Fixes" not in notes([c("feat: a")])


def git(repo, *args):
    subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)


def test_cli_in_temp_repo(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q")
    git(repo, "config", "user.name", "T")
    git(repo, "config", "user.email", "t@example.com")
    git(repo, "config", "commit.gpgsign", "false")
    git(repo, "commit", "-q", "--allow-empty", "-m", "fix: first")
    git(repo, "tag", "v1.0.37")
    git(repo, "commit", "-q", "--allow-empty", "-m", "feat: x")
    out = tmp_path / "output"
    env = {"PATH": os.environ["PATH"], "GITHUB_OUTPUT": str(out)}
    subprocess.run([sys.executable, str(SCRIPT)], cwd=repo, env=env, check=True)
    text = out.read_text()
    assert "version=1.1.0\n" in text
    assert "tag=v1.1.0\n" in text
    assert "release=true\n" in text
    assert "notes<<" in text
    assert "- feat: x (" in text


def make_repo(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q")
    git(repo, "config", "user.name", "T")
    git(repo, "config", "user.email", "t@example.com")
    git(repo, "config", "commit.gpgsign", "false")
    return repo


def run_cli(repo, tmp_path, *args):
    out = tmp_path / "output"
    env = {"PATH": os.environ["PATH"], "GITHUB_OUTPUT": str(out)}
    result = subprocess.run(
        [sys.executable, str(SCRIPT), *args],
        cwd=repo,
        env=env,
        capture_output=True,
        check=False,
        text=True,
    )
    return result, (out.read_text() if out.exists() else "")


def test_cli_head_already_tagged_writes_release_false(tmp_path):
    repo = make_repo(tmp_path)
    git(repo, "commit", "-q", "--allow-empty", "-m", "fix: a")
    git(repo, "tag", "v1.0.0")
    result, text = run_cli(repo, tmp_path)
    assert result.returncode == 0
    assert text == "release=false\n"


def test_cli_no_tags_uses_initial_version(tmp_path):
    repo = make_repo(tmp_path)
    git(repo, "commit", "-q", "--allow-empty", "-m", "feat!: a")
    result, text = run_cli(repo, tmp_path, "--initial-version", "0.3.0")
    assert result.returncode == 0
    assert "version=0.3.0\n" in text
    assert "tag=v0.3.0\n" in text
    assert "release=true\n" in text


def test_cli_refuses_shallow_clone(tmp_path):
    repo = make_repo(tmp_path)
    git(repo, "commit", "-q", "--allow-empty", "-m", "fix: a")
    git(repo, "commit", "-q", "--allow-empty", "-m", "fix: b")
    clone = tmp_path / "clone"
    git(tmp_path, "clone", "-q", "--depth", "1", f"file://{repo}", str(clone))
    result, text = run_cli(clone, tmp_path)
    assert result.returncode != 0
    assert "::error::" in result.stdout + result.stderr
    assert "fetch-depth: 0" in result.stdout + result.stderr
    assert text == ""
