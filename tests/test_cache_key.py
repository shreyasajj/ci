import json
import runpy
from pathlib import Path

import cache_key
import pytest
from cache_key import MANIFEST, main, may_save


@pytest.fixture
def job(tmp_path, monkeypatch):
    """A job's environment; returns the workspace."""
    workspace = tmp_path / "work"
    (workspace / "ci").mkdir(parents=True)
    (tmp_path / "temp").mkdir()
    (workspace / "ci/setup.sh").write_text("install\n")
    (workspace / "ci/flags.txt").write_text("-O2\n")
    values = {
        "GITHUB_WORKSPACE": workspace,
        "RUNNER_TEMP": tmp_path / "temp",
        "RUNNER_OS": "Linux",
        "RUNNER_ARCH": "X64",
        "GITHUB_EVENT_NAME": "push",
        "GITHUB_REF": "refs/heads/main",
        "GITHUB_OUTPUT": tmp_path / "output",
        "GITHUB_STEP_SUMMARY": tmp_path / "summary",
    }
    for name, value in values.items():
        monkeypatch.setenv(name, str(value))
    return workspace


def outputs(job):
    """The step outputs written since the last call."""
    file = job.parent / "output"
    lines = iter(file.read_text().splitlines())
    file.unlink()
    found = {}
    for line in lines:
        name, _, value = line.partition("=")
        if "<<" in line:
            name, _, end = line.partition("<<")
            value = "\n".join(iter(lambda: next(lines), end))
        found[name] = value
    return found


def plan(job, **changes):
    options = {
        "name": "store",
        "paths": "store",
        "files": "ci/*.sh\nci/flags.txt",
        "commands": "echo gcc 15",
        "default-branch": "main",
    } | {name.replace("_", "-"): value for name, value in changes.items()}
    assert main(["plan", *(f"--{name}={value}" for name, value in options.items())]) == 0
    return outputs(job)


def test_the_key_is_stable(job):
    first = plan(job)
    assert first["key"].startswith("store-") and len(first["key"]) == len("store-") + 16
    assert first == plan(job)
    assert plan(job, files="ci/flags.txt\nci/*.sh\nci/setup.sh")["key"] == first["key"]
    assert first["restore-keys"] == ""
    assert first["paths"] == str(job / "store")
    assert json.loads(first["ingredients"])["container"] == "host"
    assert first["key"] in (job.parent / "summary").read_text()


def test_every_ingredient_changes_the_key(job, monkeypatch):
    keys = [plan(job)["key"]]
    keys.append(plan(job, name="other")["key"])
    keys.append(plan(job, container="fedora@sha256:1")["key"])
    keys.append(plan(job, commands="echo gcc 16")["key"])
    keys.append(plan(job, files="ci/*.sh")["key"])
    (job / "ci/setup.sh").write_text("install more\n")
    keys.append(plan(job)["key"])
    monkeypatch.setenv("RUNNER_ARCH", "ARM64")
    keys.append(plan(job)["key"])
    assert len(set(keys)) == len(keys)


def test_the_same_output_of_another_command_changes_the_key(job):
    assert plan(job, commands="echo 1")["key"] != plan(job, commands="printf '1\\n'")["key"]


def test_a_slot_has_its_own_entries_and_falls_back_to_the_others(job):
    shared = plan(job, suffix="abc", restore_prefix="true")
    unit = plan(job, suffix="abc", restore_prefix="true", slot="unit")
    prefix = shared["key"].removesuffix("abc")
    assert unit["key"] == f"{prefix}unit-abc"
    assert unit["restore-keys"].splitlines() == [f"{prefix}unit-", prefix]
    assert unit["ingredients"] == shared["ingredients"]
    assert plan(job, suffix="abc", slot="unit")["restore-keys"] == ""
    assert plan(job, slot="unit")["key"] == f"{prefix}unit"


def test_the_suffix_is_no_ingredient(job):
    with_suffix = plan(job, suffix="abc", restore_prefix="true")
    without = plan(job)
    assert with_suffix["key"] == f"{without['key']}-abc"
    assert with_suffix["restore-keys"] == f"{without['key']}-"
    assert with_suffix["ingredients"] == without["ingredients"]
    assert plan(job, restore_prefix="true")["restore-keys"] == ""


def test_no_summary_file(job, monkeypatch):
    monkeypatch.delenv("GITHUB_STEP_SUMMARY")
    assert plan(job)["save"] == "true"


def test_commands_run_in_the_working_directory(job):
    assert '"ls": "flags.txt\\nsetup.sh"' in plan(job, commands="ls", directory="ci")["ingredients"]


def test_paths_below_the_workspace_and_the_temp_directory(job):
    paths = plan(job, paths="a/b\n\n $RUNNER_TEMP/ccache\n${RUNNER_TEMP}/pip")["paths"].splitlines()
    temp = job.parent / "temp"
    assert paths == [str(job / "a/b"), str(temp / "ccache"), str(temp / "pip")]


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"paths": "/etc"}, "must be relative"),
        ({"paths": "~/.cache"}, "must be relative"),
        ({"paths": "$HOME/.cache"}, "must be relative"),
        ({"paths": "$RUNNER_TEMPORARY/x"}, "must be relative"),
        ({"paths": "build/*"}, "must be relative"),
        ({"paths": "../other"}, "not below"),
        ({"paths": "a/../.."}, "not below"),
        ({"paths": "."}, "not below"),
        ({"paths": "$RUNNER_TEMP"}, "not below"),
        ({"paths": "$RUNNER_TEMP/../x"}, "not below"),
        ({"paths": "link/x"}, "not below"),
        ({"paths": ""}, "no path"),
        ({"paths": ".venv"}, "never cached"),
        ({"paths": "a/.ssh/x"}, "never cached"),
        ({"paths": "$RUNNER_TEMP/ci-out-unit-unit"}, "never cached"),
        ({"paths": "signing.key"}, "never cached"),
        ({"name": ""}, "cache-key must be"),
        ({"name": "a b"}, "cache-key must be"),
        ({"suffix": "a/b"}, "cache-key-suffix must be"),
        ({"slot": "a/b"}, "slot must be"),
        ({"files": "none/*"}, "match no file"),
        ({"files": "/etc/hosts"}, "below the workspace"),
        ({"files": "../*"}, "below the workspace"),
        ({"commands": "exit 3"}, "failed with status 3"),
        ({"commands": "false | cat"}, "failed with status 1"),
        ({"save": "sometimes"}, "cache-save must be one of"),
    ],
)
def test_refuses(job, capsys, changes, message):
    (job / "link").symlink_to("/usr")
    options = {"name": "store", "paths": "store"} | changes
    assert main(["plan", *(f"--{name}={value}" for name, value in options.items())]) == 1
    error = capsys.readouterr().err
    assert error.startswith("::error::cache: ") and message in error
    assert not (job.parent / "output").exists()


@pytest.mark.parametrize(
    ("event", "ref", "default_branch"),
    [
        ("pull_request", "refs/pull/7/merge", False),  # a fork's pull request looks the same
        ("pull_request_target", "refs/heads/main", False),
        ("workflow_run", "refs/heads/main", False),
        ("merge_group", "refs/heads/gh-readonly-queue/main/pr-7", False),
        ("workflow_dispatch", "refs/heads/feature", False),
        ("push", "refs/heads/feature", False),
        ("push", "refs/tags/main", False),
        ("push", "refs/heads/main", True),
        ("schedule", "refs/heads/main", True),
        ("workflow_dispatch", "refs/heads/main", True),
    ],
)
def test_who_may_save(event, ref, default_branch):
    assert may_save("default-branch", event, ref, "main") is default_branch
    assert may_save("never", event, ref, "main") is False
    assert may_save("always", event, ref, "main") is True


def test_who_may_save_without_a_known_default_branch():
    assert may_save("default-branch", "schedule", "refs/heads/trunk", "") is True
    assert may_save("default-branch", "push", "refs/heads/", "") is False


def seal_and_check(job, command, planned, **changes):
    values = {"paths": planned["paths"], "ingredients": planned["ingredients"]} | changes
    assert main([command, *(f"--{name}={value}" for name, value in values.items())]) == 0
    return outputs(job)


def test_round_trip(job):
    planned = plan(job, paths="store\n$RUNNER_TEMP/more")
    (job / "store").mkdir()
    (job / "store/bundle.tar").write_text("x")
    assert seal_and_check(job, "seal", planned) == {"save": "true"}
    assert json.loads((job / "store" / MANIFEST).read_text()) == json.loads(planned["ingredients"])
    assert seal_and_check(job, "check", planned) == {"kept": "true"}
    assert (job / "store/bundle.tar").exists()


@pytest.mark.parametrize("manifest", ["other", "broken", "missing"])
def test_content_from_other_ingredients_is_deleted(job, capsys, manifest):
    planned = plan(job, paths="store\nfile\nlink\nnone")
    (job / "store").mkdir()
    (job / "store/bundle.tar").write_text("x")
    (job / "file").write_text("x")
    (job / "link").symlink_to(job / "ci")
    if manifest != "missing":
        (job / "store" / MANIFEST).write_text('{"runner": "x"}' if manifest == "other" else "{")
    assert seal_and_check(job, "check", planned) == {"kept": "false"}
    assert "::warning::the restored cache was not made" in capsys.readouterr().out
    assert sorted(path.name for path in job.iterdir()) == ["ci"]
    assert (job / "ci/setup.sh").exists()


@pytest.mark.parametrize(
    "name", ["deploy.pem", "a/id_ed25519", "a/.venv/x", "junit.xml", "x/coverage.xml", ".netrc", "a.gcda"]
)
def test_content_never_cached_is_not_saved(job, capsys, name):
    planned = plan(job)
    file = job / "store" / name
    file.parent.mkdir(parents=True)
    file.write_text("x")
    assert seal_and_check(job, "seal", planned) == {"save": "false"}
    assert "never cached" in capsys.readouterr().out
    assert not (job / "store" / MANIFEST).exists()


def test_nothing_to_save(job, capsys):
    assert seal_and_check(job, "seal", plan(job)) == {"save": "false"}
    assert "nothing to save" in capsys.readouterr().out


def test_script_entry_point(job, monkeypatch):
    monkeypatch.setattr("sys.argv", ["cache_key.py", "plan", "--name=", "--paths=x"])
    with pytest.raises(SystemExit) as exit_info:
        runpy.run_path(str(Path(cache_key.__file__)), run_name="__main__")
    assert exit_info.value.code == 1
