import runpy
import subprocess
import sys

import forbid_hosts
import pytest
from forbid_hosts import glob_pattern, host_pattern, is_documentation, main, parse_hosts

HOST = "archive.neon.kde.org"


@pytest.fixture(autouse=True)
def environment(monkeypatch):
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    monkeypatch.delenv("GITHUB_WORKSPACE", raising=False)


@pytest.fixture
def repo(tmp_path):
    """A function that writes tracked files into a git repository and returns its root."""
    root = tmp_path / "repo"
    root.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)

    def add(files):
        for name, data in files.items():
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data if isinstance(data, bytes) else data.encode())
        subprocess.run(["git", "add", "-A"], cwd=root, check=True)
        return root

    return add


def run(root, capsys, *options, hosts=HOST):
    code = main(["--hosts", hosts, "--root", str(root), "--workspace", str(root), *options])
    return code, capsys.readouterr().out


def errors(out):
    return [line for line in out.splitlines() if line.startswith("::error")]


@pytest.mark.parametrize(
    "text",
    [
        "https://archive.neon.kde.org/public.key",
        "deb [signed-by=/k] http://ARCHIVE.neon.KDE.org/user noble main",
        "https://origin.archive.neon.kde.org/user",
        "user@archive.neon.kde.org:22",
        "archive.neon.kde.org.",
        "'archive.neon.kde.org'",
        "${MIRROR:-archive.neon.kde.org}",
        "lists/archive.neon.kde.org_user_dists",
    ],
)
def test_host_is_found(text):
    assert host_pattern([HOST]).findall(text) != []


@pytest.mark.parametrize(
    "text",
    [
        "xarchive.neon.kde.orgy",
        "xarchive.neon.kde.org",
        "archive.neon.kde.orgy",
        "my-archive.neon.kde.org",
        "archive.neon.kde.org-mirror.net",
        "archive.neon.kde.org.example.com",
        "archive-neon-kde-org",
        "neon.kde.org",
    ],
)
def test_other_hosts_are_not(text):
    assert host_pattern([HOST]).findall(text) == []


def test_parse_hosts():
    assert parse_hosts("# why\nA.example\n\na.EXAMPLE\n./ci/live/\n") == ["a.example", "ci/live"]


@pytest.mark.parametrize(
    "text", ["", "# only\n", "localhost", "*.neon.kde.org", "https://a.example/x", "a.example/x", "/"]
)
def test_parse_hosts_rejects(text, capsys):
    with pytest.raises(ValueError):
        parse_hosts(text)
    assert main(["--hosts", text]) == 2
    assert "::error::forbid-hosts: " in capsys.readouterr().out


@pytest.mark.parametrize(
    ("glob", "path", "match"),
    [
        (".github/workflows/live.yml", ".github/workflows/live.yml", True),
        (".github/workflows/live.yml", ".github/workflows/liveXyml", False),
        ("./ci/*.sh", "ci/a.sh", True),
        ("ci/*.sh", "ci/sub/a.sh", False),
        ("ci/?.sh", "ci/a.sh", True),
        ("ci/**", "ci/sub/a.sh", True),
        ("ci/", "ci/sub/a.sh", True),
        ("**/a.sh", "a.sh", True),
        ("**/a.sh", "x/y/a.sh", True),
        ("**/a.sh", "x/ya.sh", False),
    ],
)
def test_glob(glob, path, match):
    assert bool(glob_pattern(glob).fullmatch(path)) is match


@pytest.mark.parametrize(
    ("path", "documentation"),
    [
        ("README.md", True),
        ("sub/notes.rst", True),
        ("LICENSE", True),
        ("CHANGELOG.txt", True),
        ("docs/guide.html", True),
        ("docs/build.sh", False),
        ("docs/Dockerfile", False),
        ("CMakeLists.txt", False),
        ("requirements.txt", False),
        ("readme.py", False),
    ],
)
def test_is_documentation(path, documentation):
    assert is_documentation(path) is documentation


@pytest.mark.parametrize(
    "name",
    [
        ".github/workflows/ci.yml",
        "ci/setup.sh",
        "Dockerfile",
        "deep/er/Dockerfile",
        "tests/status.Dockerfile",
        "compose.yaml",
        "tool.py",
        "CMakeLists.txt",
        "pyproject.toml",
        "config.json",
        "setup.cfg",
        "script-without-suffix",
    ],
)
def test_a_mention_fails_in_every_kind_of_file(repo, capsys, name):
    root = repo({name: f"first\n  url = https://{HOST}/key, 100%\n", "ok.py": "pass\n"})
    code, out = run(root, capsys)
    assert code == 1
    line = f"::error file={name},line=2::{HOST} must not be used here: url = https://{HOST}/key, 100%25"
    assert errors(out) == [line]
    assert f"| {name} | 2 | {HOST} | url = https://{HOST}/key, 100% |" in out


def test_skipped_files(repo, capsys):
    root = repo(
        {"README.md": HOST, "docs/a.txt": HOST, "logo.png": b"\x89PNG\0" + HOST.encode(), "ok.sh": "true\n"}
    )
    (root / "link.sh").symlink_to("README.md")
    (root / "gone.sh").write_text("true\n")
    subprocess.run(["git", "add", "-A"], cwd=root, check=True)
    (root / "gone.sh").unlink()
    (root / "untracked.sh").write_text(HOST)
    code, out = run(root, capsys)
    assert code == 0
    assert "Scanned 1 of 6 git-tracked files" in out and "✅ 1 files, none mentions" in out


def test_allowed_files(repo, capsys):
    root = repo({"ci/live.sh": HOST, "ci/other.sh": "true\n"})
    code, out = run(root, capsys, "--allow", "ci/live.sh\nci/moved.sh")
    assert code == 0
    assert "Allowed to mention them: ci/live.sh (1)" in out
    assert "::warning::forbid-hosts: the allowed path ci/moved.sh matches no file" in out
    assert out.count("::warning::") == 1


def test_using_an_allowed_file_from_elsewhere(repo, capsys):
    root = repo(
        {
            "ci/live.sh": f"curl https://{HOST}\n",
            "ci/live/Dockerfile": f"FROM {HOST}/x\n",
            "a.yml": 'run: sh "$ROOT/ci/live.sh"\n',
            "b.yml": "run: docker build ci/live\n",
            "c.yml": "run: sh ci/live-other.sh; sh ci/alive.sh\n",
        }
    )
    options = ("--allow", "ci/live.sh\nci/live/*")
    code, out = run(root, capsys, *options, hosts=f"{HOST}\nci/live.sh\nci/live/")
    assert code == 1
    assert [line.split("::")[1] for line in errors(out)] == [
        "error file=a.yml,line=1",
        "error file=b.yml,line=1",
    ]


CALLER = f"""jobs:
  ci:
    uses: owner/ci/.github/workflows/cpp.yml@latest
    with:
      forbid-hosts: |
        {HOST}
        ci/live.sh

      forbid-hosts-allow: ci/live.sh  # the live check
      lint: |
        a: true
"""


def test_the_callers_own_list_is_not_a_mention(repo, capsys):
    hosts = f"{HOST}\nci/live.sh"
    root = repo({"ci.yml": CALLER, "ci/live.sh": HOST})
    assert run(root, capsys, "--allow", "ci/live.sh", hosts=hosts)[0] == 0
    # The same names anywhere else in that file are.
    repo({"ci.yml": CALLER + f"        b: {HOST}\n      setup: |\n        {HOST}\n"})
    code, out = run(root, capsys, "--allow", "ci/live.sh", hosts=hosts)
    assert code == 1
    assert [line.split("::")[1] for line in errors(out)] == [
        "error file=ci.yml,line=12",
        "error file=ci.yml,line=14",
    ]


def test_a_setting_holds_only_names(repo, capsys):
    text = f"forbid-hosts: |\n  curl https://{HOST}\n"
    assert run(repo({"ci.yml": text}), capsys)[0] == 1
    # `hosts:` means something else in other files, and only YAML has the setting.
    assert run(repo({"ci.yml": f"hosts: {HOST}\n"}), capsys)[0] == 1
    step = f'- uses: owner/ci/actions/forbid-hosts@latest\n  with:\n    hosts: "{HOST}"\n'
    assert run(repo({"ci.yml": step}), capsys)[0] == 0
    assert run(repo({"ci.sh": f"forbid-hosts: {HOST}\n"}), capsys)[0] == 1


def test_shell_default_without_colon(repo, capsys):
    assert run(repo({"a.sh": f"${{MIRROR-{HOST}}}\n"}), capsys)[0] == 1


def test_annotations_are_relative_to_the_workspace(repo, capsys):
    root = repo({"project/a.sh": HOST, "b.sh": HOST})
    code = main(["--hosts", HOST, "--root", str(root / "project"), "--workspace", str(root)])
    assert code == 1
    (error,) = errors(capsys.readouterr().out)
    assert error.startswith("::error file=project/a.sh,line=1::")


@pytest.mark.parametrize("git", [True, False])
def test_outside_a_repository_the_directory_is_walked(tmp_path, capsys, monkeypatch, git):
    if git:
        monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
    else:
        monkeypatch.setenv("PATH", str(tmp_path))
    root = tmp_path / "tree"
    (root / ".git").mkdir(parents=True)
    (root / ".git" / "config").write_text(HOST)
    (root / "sub").mkdir()
    (root / "sub" / "a.sh").write_text(HOST)
    code, out = run(root, capsys)
    assert code == 1
    assert "Scanned 1 of 1 files (not a git repository, so all of them)" in out
    assert len(errors(out)) == 1


def test_nothing_to_scan_fails(repo, tmp_path, capsys):
    code, out = run(repo({}), capsys)
    assert code == 2 and "no files to scan" in out
    code, out = run(tmp_path / "missing", capsys)
    assert code == 2 and "no such directory" in out


def test_long_tables_are_cut(repo, capsys):
    root = repo({"a.sh": f"{HOST}\n" * 230})
    code, out = run(root, capsys)
    assert code == 1
    assert len(errors(out)) == 230 and "… 30 more" in out


def test_summary_file(repo, tmp_path, monkeypatch, capsys):
    summary = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    assert run(repo({"a.sh": "true"}), capsys, "--title", "Hosts")[0] == 0
    assert summary.read_text().startswith("## Hosts\n")


def test_script_entry_point(repo, monkeypatch):
    root = repo({"a.sh": HOST})
    monkeypatch.setattr(sys, "argv", ["forbid_hosts.py", "--hosts", HOST, "--root", str(root)])
    with pytest.raises(SystemExit) as info:
        runpy.run_path(forbid_hosts.__file__, run_name="__main__")
    assert info.value.code == 1
