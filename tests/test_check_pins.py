import argparse
import runpy
import subprocess
import sys

import check_pins
import pytest

SHA = "3d3c42e5aac5ba805825da76410c181273ba90b1"


def test_tag_ref_rejected():
    assert check_pins.check_ref("actions/checkout@v7", "") is not None


def test_sha_without_version_comment_rejected():
    assert check_pins.check_ref(f"actions/checkout@{SHA}", "") is not None
    assert check_pins.check_ref(f"actions/checkout@{SHA}", "# latest") is not None


def test_sha_with_comment_ok():
    assert check_pins.check_ref(f"actions/checkout@{SHA}", "# v7.0.1") is None
    assert check_pins.check_ref(f"hacs/action@{SHA}", "# main 2026-12-02") is None
    assert check_pins.check_ref(f"a/b/c@{SHA}", "# master 2026-12-02") is None


def test_local_and_self_refs_ok():
    assert check_pins.check_ref("./x", "") is None
    assert check_pins.check_ref("$/actions/report", "") is None
    assert check_pins.check_ref("docker://alpine@sha256:" + "a" * 64, "") is None
    assert check_pins.check_ref("docker://alpine:3", "") is not None


def test_short_sha_rejected():
    assert check_pins.check_ref("actions/checkout@3d3c42e", "# v7.0.1") is not None


def test_find_uses_forms():
    text = (
        "steps:\n"
        f"  - uses: actions/checkout@{SHA} # v7.0.1\n"
        f"    uses: 'actions/setup-python@{SHA}'  # v7.1.0\n"
        '  - uses: "./x"\n'
        "  - run: echo uses: nope\n"
    )
    assert check_pins.find_uses(text) == [
        (2, f"actions/checkout@{SHA}", "# v7.0.1"),
        (3, f"actions/setup-python@{SHA}", "# v7.1.0"),
        (4, "./x", ""),
    ]


def test_runtime_check_uses_gh(monkeypatch, tmp_path):
    calls = []

    def fake_gh(args):
        calls.append(args)
        return "name: x\nruns:\n  using: 'node20'\n  main: index.js\n"

    monkeypatch.setattr(check_pins, "_gh", fake_gh)
    assert check_pins.runtime("actions/checkout", SHA) == "node20"
    assert "contents/action.yml" in calls[0][1]
    assert check_pins.runtime("gradle/actions/setup-gradle", SHA) == "node20"
    assert "contents/setup-gradle/action.yml" in calls[1][1]

    f = tmp_path / "w.yml"
    f.write_text(f"- uses: actions/checkout@{SHA} # v7.0.1\n")
    problems = check_pins.check_files([f], online=True)
    assert len(problems) == 1 and "node20" in problems[0]


def _violations(tmp_path, text):
    f = tmp_path / "w.yml"
    f.write_text(text)
    return check_pins.check_files([f])


def test_unparseable_uses_flagged(tmp_path):
    assert _violations(tmp_path, "- uses: ${{ matrix.a }}\n")
    assert _violations(tmp_path, "- uses: o/r@v1 extra\n")
    assert _violations(tmp_path, "- {uses: o/r@v1}\n")
    assert _violations(tmp_path, "- uses:\n")


def test_uses_in_run_block_skipped(tmp_path):
    text = "steps:\n  - run: |\n      echo\n      uses: a/b@v1\n  - uses: ./x\n"
    assert _violations(tmp_path, text) == []


def test_uses_in_description_block_skipped(tmp_path):
    text = "description: >-\n  uses: a/b@v1\nruns:\n  using: composite\n"
    assert _violations(tmp_path, text) == []
    # a sibling key after the block is still scanned
    text = "- run: |\n    x\n  uses: a/b@v1\n"
    assert len(_violations(tmp_path, text)) == 1


def test_missing_file_reported(tmp_path):
    problems = check_pins.check_files([tmp_path / "nope.yml"])
    assert len(problems) == 1 and "cannot read" in problems[0]


def _runtime_of(monkeypatch, action_yml):
    monkeypatch.setattr(check_pins, "_gh", lambda args: action_yml)
    return check_pins.runtime("o/r", SHA)


def test_runtime_handles_comment_after_runs_key(monkeypatch):
    text = "name: x\nruns: # how it runs\n  using: node24\n"
    assert _runtime_of(monkeypatch, text) == "node24"


def test_runtime_skips_column_zero_comments_inside_runs(monkeypatch):
    text = "runs:\n# a comment at column 0\n  using: composite\n"
    assert _runtime_of(monkeypatch, text) == "composite"


def test_runtime_unknown_without_runs_using(monkeypatch):
    assert _runtime_of(monkeypatch, "name: x\nruns:\nbranding:\n  using: nope\n") == "unknown"


def test_runtime_lookup_failure_carries_gh_stderr(monkeypatch):
    def fail(args):
        raise subprocess.CalledProcessError(1, ["gh"], stderr="HTTP 404: Not Found\n")

    monkeypatch.setattr(check_pins, "_gh", fail)
    with pytest.raises(RuntimeError) as info:
        check_pins.runtime("o/r", SHA)
    assert str(info.value) == f"could not look up o/r@{SHA}: HTTP 404: Not Found"


def test_runtime_falls_back_to_action_yaml(monkeypatch):
    calls = []

    def fake(args):
        calls.append(args[1])
        if "action.yml?" in args[1]:
            raise subprocess.CalledProcessError(1, ["gh"], stderr="404")
        return "runs:\n  using: docker\n"

    monkeypatch.setattr(check_pins, "_gh", fake)
    assert check_pins.runtime("o/r", SHA) == "docker"
    assert "action.yaml?" in calls[1]


def test_gh_wrapper_returns_stdout_and_passes_args(monkeypatch):
    seen = {}

    def fake_run(cmd, **kwargs):
        seen["cmd"] = cmd
        return subprocess.CompletedProcess(cmd, 0, stdout="body", stderr="")

    monkeypatch.setattr(check_pins.subprocess, "run", fake_run)
    assert check_pins._gh(["api", "x"]) == "body"
    assert seen["cmd"] == ["gh", "api", "x"]


def test_online_check_reports_lookup_failure_for_each_use_but_looks_up_once(monkeypatch, tmp_path):
    calls = []

    def fail(args):
        calls.append(args)
        raise subprocess.CalledProcessError(1, ["gh"], stderr="rate limited")

    monkeypatch.setattr(check_pins, "_gh", fail)
    f = tmp_path / "w.yml"
    f.write_text(
        f"- uses: o/r@{SHA} # v1.0.0\n"
        f"- uses: o/r@{SHA} # v1.0.0\n"
        "- uses: ./local\n"
        "- uses: docker://alpine@sha256:" + "a" * 64 + "\n"
        f"- uses: o/r/.github/workflows/x.yml@{SHA} # v1.0.0\n"
    )
    problems = check_pins.check_files([f], online=True)
    assert len(problems) == 2
    assert all("could not look up o/r@" in p and "rate limited" in p for p in problems)
    assert len(calls) == 2  # action.yml and action.yaml, once for the cached ref


def test_online_check_accepts_allowed_runtime(monkeypatch, tmp_path):
    monkeypatch.setattr(check_pins, "_gh", lambda args: "runs:\n  using: node24\n")
    f = tmp_path / "w.yml"
    f.write_text(f"- uses: o/r@{SHA} # v1.0.0\n")
    assert check_pins.check_files([f], online=True) == []


def test_pin_violation_skips_online_lookup(monkeypatch, tmp_path):
    monkeypatch.setattr(check_pins, "_gh", lambda args: pytest.fail("must not call gh"))
    f = tmp_path / "w.yml"
    f.write_text("- uses: o/r@v1\n")
    assert len(check_pins.check_files([f], online=True)) == 1


def test_blank_lines_and_comments_are_ignored():
    assert check_pins.find_uses("\n   \n# uses: a/b@v1\n") == []


def test_expand_walks_directories_for_yaml_only(tmp_path):
    (tmp_path / "sub").mkdir()
    (tmp_path / "a.yml").write_text("")
    (tmp_path / "sub" / "b.yaml").write_text("")
    (tmp_path / "sub" / "c.txt").write_text("")
    single = tmp_path / "c.txt"
    got = check_pins.expand([str(tmp_path), str(single)])
    assert got == [tmp_path / "a.yml", tmp_path / "sub" / "b.yaml", single]


def test_main_prints_problems_and_returns_one(tmp_path, capsys):
    f = tmp_path / "w.yml"
    f.write_text("- uses: o/r@v1\n")
    assert check_pins.main([str(f)]) == 1
    assert f"{f}:1: o/r@v1: must be pinned" in capsys.readouterr().out


def test_main_clean_returns_zero(tmp_path, capsys):
    f = tmp_path / "w.yml"
    f.write_text("- uses: ./x\n")
    assert check_pins.main([str(tmp_path)]) == 0
    assert capsys.readouterr().out == ""


def test_main_online_flag_reaches_check_files(monkeypatch, tmp_path):
    monkeypatch.setattr(check_pins, "_gh", lambda args: "runs:\n  using: node20\n")
    f = tmp_path / "w.yml"
    f.write_text(f"- uses: o/r@{SHA} # v1.0.0\n")
    assert check_pins.main(["--online", str(f)]) == 1
    assert check_pins.main([str(f)]) == 0


def test_script_entry_point(tmp_path, monkeypatch):
    f = tmp_path / "w.yml"
    f.write_text("- uses: ./x\n")
    monkeypatch.setattr(sys, "argv", ["check_pins.py", str(f)])
    with pytest.raises(SystemExit) as info:
        runpy.run_path(check_pins.__file__, run_name="__main__")
    assert info.value.code == 0


ALLOW = [("shreyasajj/ci", "latest")]


def test_allowed_ref_accepted_without_comment():
    assert check_pins.check_ref("shreyasajj/ci/.github/workflows/python.yml@latest", "", ALLOW) is None
    assert check_pins.check_ref("shreyasajj/ci/actions/node-setup@latest", "", ALLOW) is None
    assert check_pins.check_ref("shreyasajj/ci@latest", "", ALLOW) is None


def test_allowed_ref_only_matches_its_repository_and_ref():
    assert check_pins.check_ref("shreyasajj/ci/actions/x@v1", "", ALLOW) is not None
    assert check_pins.check_ref("shreyasajj/other/actions/x@latest", "", ALLOW) is not None
    assert check_pins.check_ref("actions/checkout@latest", "", ALLOW) is not None
    assert check_pins.check_ref("shreyasajj/ci-fork/x@latest", "", ALLOW) is not None
    assert check_pins.check_ref("shreyasajj/ci/x@latest", "") is not None
    # third-party actions still need a SHA and a version comment
    assert check_pins.check_ref(f"actions/checkout@{SHA}", "# v7.0.1", ALLOW) is None
    assert check_pins.check_ref(f"actions/checkout@{SHA}", "", ALLOW) is not None


def test_parse_allow_ref():
    assert check_pins.parse_allow_ref("shreyasajj/ci@latest") == ("shreyasajj/ci", "latest")
    for bad in ("shreyasajj/ci", "shreyasajj@latest", "a/b/c@latest", "a/b@", "a/b@x y"):
        with pytest.raises(argparse.ArgumentTypeError):
            check_pins.parse_allow_ref(bad)


def test_check_files_passes_allowed_refs(tmp_path):
    f = tmp_path / "w.yml"
    f.write_text("- uses: shreyasajj/ci/actions/x@latest\n- uses: o/r@latest\n")
    problems = check_pins.check_files([f], allowed=ALLOW)
    assert len(problems) == 1 and "o/r@latest" in problems[0]


def test_main_allow_ref_option(tmp_path, capsys):
    f = tmp_path / "w.yml"
    f.write_text("- uses: shreyasajj/ci/.github/workflows/python.yml@latest\n")
    assert check_pins.main([str(f)]) == 1
    assert check_pins.main(["--allow-ref", "shreyasajj/ci@latest", str(f)]) == 0
    assert check_pins.main(["--allow-ref", "o/r@v1", "--allow-ref", "shreyasajj/ci@latest", str(f)]) == 0
    with pytest.raises(SystemExit):
        check_pins.main(["--allow-ref", "nope", str(f)])
