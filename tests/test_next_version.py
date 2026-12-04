import runpy
import subprocess
import sys

import next_version as nv
import pytest
from next_version import Commit, bump, next_version, notes, parse_tag


def c(subject, body="", sha="abcdef1234567"):
    return Commit(sha=sha, subject=subject, body=body)


def test_parse_tag_ignores_prerelease_and_non_semver():
    assert parse_tag("v1.2.3") == (1, 2, 3)
    assert parse_tag("v1.2.0-rc1") is None
    assert parse_tag("build-12") is None
    assert parse_tag("1.2.3") is None
    assert parse_tag("v1.2") is None
    assert parse_tag("v١.٢.٣") is None  # non-ASCII digits are not versions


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


def test_notes_keep_all_commits_up_to_the_cap():
    commits = [c(f"fix: f{i}", sha=f"{i:07d}aaa") for i in range(200)]
    text = notes(commits)
    assert text.count("\n- ") + text.startswith("- ") == 200
    assert "more commits" not in text


def test_notes_cap_keeps_the_newest_commits():
    # git log lists the newest commit first.
    commits = [c(f"feat: n{i}", sha=f"{i:07d}aaa") for i in range(150)]
    commits += [c(f"fix: o{i}", sha=f"{i:07d}bbb") for i in range(100)]
    text = notes(commits)
    lines = [line for line in text.splitlines() if line.startswith("- ")]
    assert len(lines) == 200
    assert "- feat: n0 (0000000)" in text
    assert "- fix: o49 (0000049)" in text
    assert "fix: o50 " not in text
    assert text.endswith("\n\n… and 50 more commits")


def git(repo, *args):
    return subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, text=True).stdout


def make_repo(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q")
    git(repo, "config", "user.name", "T")
    git(repo, "config", "user.email", "t@example.com")
    git(repo, "config", "commit.gpgsign", "false")
    return repo


def run_cli(repo, tmp_path, monkeypatch, *args):
    """Run main() in-process inside repo; return (exit code, GITHUB_OUTPUT text)."""
    out = tmp_path / "output"
    monkeypatch.chdir(repo)
    monkeypatch.setenv("GITHUB_OUTPUT", str(out))
    code = nv.main(list(args))
    return code, (out.read_text() if out.exists() else "")


def test_cli_in_temp_repo(tmp_path, monkeypatch):
    repo = make_repo(tmp_path)
    git(repo, "commit", "-q", "--allow-empty", "-m", "fix: first")
    git(repo, "tag", "v1.0.37")
    git(repo, "commit", "-q", "--allow-empty", "-m", "feat: x")
    code, text = run_cli(repo, tmp_path, monkeypatch)
    assert code == 0
    assert "version=1.1.0\n" in text
    assert "tag=v1.1.0\n" in text
    assert "release=true\n" in text
    assert "notes<<" in text
    assert "- feat: x (" in text
    assert "fix: first" not in text


def add_commits(repo, subjects):
    """Append one empty commit per subject to HEAD (oldest first) in a single git call."""
    parent = git(repo, "rev-parse", "HEAD").strip()
    stream = []
    for i, subject in enumerate(subjects):
        msg = subject.encode()
        stream.append(
            f"commit refs/heads/main\nmark :{i + 1}\ncommitter T <t@example.com> {1700000000 + i} +0000\n"
        )
        stream.append(f"data {len(msg)}\n{subject}\n")
        stream.append(f"from {parent}\n\n" if i == 0 else f"from :{i}\n\n")
    subprocess.run(
        ["git", "fast-import", "--quiet", "--force"], cwd=repo, check=True, input="".join(stream), text=True
    )
    git(repo, "checkout", "-q", "-B", "main", "refs/heads/main")


@pytest.mark.parametrize("tagged", [False, True])
def test_cli_caps_release_notes(tmp_path, monkeypatch, tagged):
    repo = make_repo(tmp_path)
    git(repo, "commit", "-q", "--allow-empty", "-m", "fix: base")
    if tagged:
        git(repo, "tag", "v1.0.0")
    add_commits(repo, [f"fix: c{i}" for i in range(1, 251)])
    code, text = run_cli(repo, tmp_path, monkeypatch)
    assert code == 0
    assert "- fix: c250 (" in text and "- fix: c51 (" in text
    assert "fix: c50 " not in text and "fix: base" not in text
    more = 51 if not tagged else 50
    assert f"\n\n… and {more} more commits\n" in text


def test_cli_head_already_tagged_writes_release_false(tmp_path, monkeypatch):
    repo = make_repo(tmp_path)
    git(repo, "commit", "-q", "--allow-empty", "-m", "fix: a")
    git(repo, "tag", "v1.0.0")
    code, text = run_cli(repo, tmp_path, monkeypatch)
    assert code == 0
    assert text == "release=false\n"


def test_cli_no_tags_uses_initial_version(tmp_path, monkeypatch):
    repo = make_repo(tmp_path)
    git(repo, "commit", "-q", "--allow-empty", "-m", "feat!: a")
    code, text = run_cli(repo, tmp_path, monkeypatch, "--initial-version", "0.3.0")
    assert code == 0
    assert "version=0.3.0\n" in text
    assert "tag=v0.3.0\n" in text
    assert "release=true\n" in text


def test_cli_rejects_bad_initial_version(tmp_path, monkeypatch, capsys):
    repo = make_repo(tmp_path)
    with pytest.raises(SystemExit) as info:
        run_cli(repo, tmp_path, monkeypatch, "--initial-version", "1.0")
    assert info.value.code == 2
    assert "MAJOR.MINOR.PATCH" in capsys.readouterr().err


def test_cli_refuses_shallow_clone(tmp_path, monkeypatch, capsys):
    repo = make_repo(tmp_path)
    git(repo, "commit", "-q", "--allow-empty", "-m", "fix: a")
    git(repo, "commit", "-q", "--allow-empty", "-m", "fix: b")
    clone = tmp_path / "clone"
    git(tmp_path, "clone", "-q", "--depth", "1", f"file://{repo}", str(clone))
    code, text = run_cli(clone, tmp_path, monkeypatch)
    assert code == 1
    out = capsys.readouterr().out
    assert "::error::" in out and "fetch-depth: 0" in out
    assert text == ""


def test_cli_keeps_the_original_tag_string_for_the_log_range(tmp_path, monkeypatch):
    repo = make_repo(tmp_path)
    git(repo, "commit", "-q", "--allow-empty", "-m", "feat: before the tag")
    git(repo, "tag", "v01.2.3")
    git(repo, "commit", "-q", "--allow-empty", "-m", "fix: after the tag")
    code, text = run_cli(repo, tmp_path, monkeypatch)
    assert code == 0
    assert "version=1.2.4\n" in text
    assert "fix: after the tag" in text
    assert "before the tag" not in text


def test_cli_prefers_the_highest_tag_reachable_from_head(tmp_path, monkeypatch):
    repo = make_repo(tmp_path)
    git(repo, "commit", "-q", "--allow-empty", "-m", "fix: a")
    git(repo, "tag", "v1.0.0")
    git(repo, "commit", "-q", "--allow-empty", "-m", "fix: b")
    git(repo, "tag", "v1.0.1")
    git(repo, "tag", "v1.0.2-rc1")
    git(repo, "commit", "-q", "--allow-empty", "-m", "feat: c")
    code, text = run_cli(repo, tmp_path, monkeypatch)
    assert code == 0
    assert "version=1.1.0\n" in text
    assert "- feat: c (" in text and "fix: b" not in text


def test_commit_with_multiline_body_and_breaking_footer(tmp_path, monkeypatch):
    repo = make_repo(tmp_path)
    git(repo, "commit", "-q", "--allow-empty", "-m", "chore: first")
    git(repo, "tag", "v1.0.0")
    git(repo, "commit", "-q", "--allow-empty", "-m", "chore: drop api", "-m", "BREAKING CHANGE: gone")
    code, text = run_cli(repo, tmp_path, monkeypatch)
    assert code == 0
    assert "version=2.0.0\n" in text
    assert "### Breaking changes" in text


def test_git_failure_surfaces_stderr(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
    monkeypatch.setenv("LC_ALL", "C")  # git's message is matched below
    plain = tmp_path / "plain"
    plain.mkdir()
    code, text = run_cli(plain, tmp_path, monkeypatch)
    assert code == 1
    out = capsys.readouterr().out
    assert out.startswith("::error::git rev-parse --is-shallow-repository failed")
    assert "not a git repository" in out
    assert text == ""


def test_write_outputs_to_stdout_without_github_output(tmp_path, monkeypatch, capsys):
    repo = make_repo(tmp_path)
    git(repo, "commit", "-q", "--allow-empty", "-m", "fix: a")
    monkeypatch.chdir(repo)
    monkeypatch.delenv("GITHUB_OUTPUT", raising=False)
    assert nv.main([]) == 0
    out = capsys.readouterr().out
    assert out.startswith("release=true\nversion=0.1.0\ntag=v0.1.0\nnotes<<EOF_")


def test_write_outputs_uses_delimiter_for_multiline_values(tmp_path, monkeypatch):
    out = tmp_path / "o"
    monkeypatch.setenv("GITHUB_OUTPUT", str(out))
    nv._write_outputs({"a": "x\ny", "b": "z"})
    lines = out.read_text().split("\n")
    delim = lines[0].removeprefix("a<<")
    assert lines[1:4] == ["x", "y", delim] and lines[4] == "b=z"


def test_script_entry_point(tmp_path, monkeypatch):
    repo = make_repo(tmp_path)
    git(repo, "commit", "-q", "--allow-empty", "-m", "fix: a")
    git(repo, "tag", "v1.0.0")
    out = tmp_path / "output"
    monkeypatch.chdir(repo)
    monkeypatch.setenv("GITHUB_OUTPUT", str(out))
    monkeypatch.setattr(sys, "argv", ["next_version.py"])
    with pytest.raises(SystemExit) as info:
        runpy.run_path(nv.__file__, run_name="__main__")
    assert info.value.code == 0
    assert out.read_text() == "release=false\n"
