import runpy
from pathlib import Path

import pytest
import workflow_policy
from workflow_policy import check, main

SHA = "0123456789012345678901234567890123456789"
SHARED = "shreyasajj/ci/.github/workflows"


def workflow(jobs, on="  push:\n    branches: [main]\n  pull_request:\n"):
    return f"name: CI\non:\n{on}\npermissions: {{}}\n\njobs:\n{jobs}"


def job(name, *steps, extra=""):
    text = f"  {name}:\n    runs-on: ubuntu-latest\n{extra}    steps:\n"
    return text + "".join(f"      - name: Step\n        {step}\n" for step in steps)


def problems(jobs, **files):
    return check({"ci.yml": workflow(jobs)} | {f"{name}.yml": text for name, text in files.items()})


GOOD = f"""  ci:
    # combine-levels and caches are for the level jobs, ccache too
    uses: {SHARED}/cpp.yml@latest
    with:
      cache-paths: store
      cache-save: default-branch
      compiler-cache: ccache
      unit: sh run.sh
  package:
    uses: ./.github/workflows/package.yml
    with:
      artifact: package-files
  report:
    needs: [ci, package]
    if: always()
    uses: {SHARED}/report.yml@latest
  build:
    needs: report
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@{SHA} # v7
        with:
          persist-credentials: false
      - uses: shreyasajj/ci/actions/python-setup@latest
        with:
          pip-cache: false
          name: x
      - name: Build
        run: |
          make release
      - name: Upload
        uses: actions/upload-artifact@{SHA}
        with:
          name: release-dist
  publish:
    needs: build
    uses: {SHARED}/publish.yml@latest
"""
PACKAGE = workflow(
    job(
        "files",
        f"uses: actions/upload-artifact@{SHA}\n        with:\n          name: ${{{{ inputs.artifact }}}}",
    )
    + job(
        "install",
        f"uses: actions/download-artifact@{SHA}\n        with:\n          name: ${{{{ inputs.artifact }}}}",
    ),
    on="  workflow_call:\n    inputs:\n      artifact:\n        type: string\n",
)


def test_accepts_caches_of_the_level_jobs():
    assert problems(GOOD, package=PACKAGE) == []


@pytest.mark.parametrize("name", ["build", "package", "publish"])
@pytest.mark.parametrize(
    ("step", "message"),
    [
        (f"uses: actions/cache/restore@{SHA}", "uses a cache"),
        ("uses: shreyasajj/ci/actions/cache-restore@latest", "uses a cache"),
        ("uses: shreyasajj/ci/actions/level-image@latest", "uses a cache"),
        ("uses: shreyasajj/ci/actions/compiler-cache@latest", "uses a cache"),
        (
            "uses: shreyasajj/ci/actions/python-setup@latest\n        with:\n          pip-cache: true",
            "uses a cache",
        ),
        (
            f"uses: docker/build-push-action@{SHA}\n        with:\n          cache-from: type=gha",
            "uses a cache",
        ),
        ("run: cmake -DCMAKE_CXX_COMPILER_LAUNCHER=x .", "uses a compiler cache"),
        ("run: ccache gcc a.c", "uses a compiler cache"),
        (f"uses: actions/download-artifact@{SHA}", "without naming one"),
        (f"uses: actions/download-artifact@{SHA}\n        with:\n          path: x", "without naming one"),
        (
            f"uses: actions/download-artifact@{SHA}\n        with:\n          name: files-ci",
            "downloads files-ci",
        ),
    ],
)
def test_release_jobs_use_no_cache_and_no_foreign_file(name, step, message):
    found = problems(job("test", step) + job(name, "run: true", step))
    assert len(found) == 1
    assert f"release job {name}" in found[0] and message in found[0]


def test_release_jobs_through_the_shared_workflows():
    call = f"    uses: {SHARED}/cpp.yml@latest\n    with:\n"
    found = problems(f"  build:\n{call}      cache-paths: x\n      download-artifacts: files-*\n")
    assert ["uses a cache" in found[0], "artifacts of other jobs" in found[1], len(found)] == [True, True, 2]
    assert problems(f'  build:\n{call}      cache-paths: ""\n      download-artifacts: ""\n') == []


def test_a_job_that_uploads_a_release_is_one():
    upload = f"uses: actions/upload-artifact@{SHA}\n        with:\n          name: release-x"
    restore = f"uses: actions/cache/restore@{SHA}"
    assert "release job assets uses a cache" in problems(job("assets", restore, upload))[0]
    assert problems(job("assets", restore, upload.replace("release-", ""))) == []


def test_the_workflow_a_release_job_calls_is_checked():
    called = PACKAGE + "      - run: ccache --version\n"
    found = problems(GOOD + "  other:\n    uses: ./.github/workflows/package.yml\n", package=called)
    assert found == ["package.yml:25: release job install uses a compiler cache: - run: ccache --version"]


def test_workflows_that_call_each_other_end():
    call = "  build:\n    uses: ./.github/workflows/ci.yml\n"
    assert problems(call) == []
    assert problems("  build:\n    uses: ./.github/workflows/missing.yml\n") == []


@pytest.mark.parametrize(
    ("step", "message"),
    [
        (f"uses: actions/cache@{SHA}", "saves on every ref"),
        (f'uses: "actions/cache@{SHA}"', "saves on every ref"),
        (f"uses: actions/cache/save@{SHA}", "needs an `if:`"),
        (f"if: success()\n        uses: actions/cache/save@{SHA}", "needs an `if:`"),
        (f"uses: actions/setup-python@{SHA}\n        with:\n          cache: pip", "is saved on every ref"),
        ("uses: x/y@z\n        with:\n          cache-save: always", "cache-save is 'always'"),
        ("uses: x/y@z\n        with:\n          cache-save: ${{ inputs.save }}", "cache-save is"),
        (
            "uses: shreyasajj/ci/actions/cache-restore@v\n        with:\n          save: always",
            "save is 'always'",
        ),
    ],
)
def test_only_the_default_branch_saves(step, message):
    found = problems(job("test", step))
    assert len(found) == 1 and message in found[0]


def test_a_guarded_save():
    condition = "if: github.ref_name == github.event.repository.default_branch"
    steps = (
        f"{condition}\n        uses: actions/cache/save@{SHA}",
        f"if: github.ref == 'refs/heads/main'\n        uses: actions/cache/save@{SHA}",
        f"uses: actions/setup-python@{SHA}",
        "uses: x/y@z\n        with:\n          save: always",
        f"uses: actions/setup-python@{SHA}\n        with:\n          cache: ''",
    )
    assert problems(job("test", *steps)) == []


@pytest.mark.parametrize(
    "on", ["on:\n  pull_request_target:\n", "on: [push, workflow_run]\n", '"on":\n  workflow_run:\n']
)
def test_no_trigger_that_runs_a_pull_request_on_the_default_branch(on):
    found = check({"x.yml": f"{on}jobs:\n{job('a', 'run: true')}"})
    assert len(found) == 1 and "runs on the default branch" in found[0]
    assert check({"x.yml": f"on: push\njobs:\n{job('a', 'run: echo pull_request_target')}"}) == []


@pytest.mark.parametrize(
    "text",
    [
        "on: push\n",
        "on: push\njobs: {a: {runs-on: x}}\n",
        "on: push\njobs:\n",
        "on: push\njobs:\n  a: {runs-on: x}\n",
        "on: push\njobs:\n  a: *other\n",
        "on: push\njobs:\n    a:\n      runs-on: x\n  b:\n    runs-on: x\n",
    ],
)
def test_what_cannot_be_read_fails(text):
    found = check({"x.yml": text})
    assert len(found) == 1 and "cannot be read" in found[0]


def test_odd_but_readable_layouts():
    """Anchors, a list at the indent of its key, keys after the steps, a job without steps."""
    text = f"""on: push
jobs:
    build: &build
        steps:
        - uses: actions/checkout@{SHA}

        - run: true
        outputs:
            cache: x
    empty:
        steps:
"""
    assert check({"x.yml": text}) == ["x.yml:9: release job build uses a cache: cache: x"]


def test_main(tmp_path, capsys):
    assert main([str(tmp_path)]) == 1
    assert "no workflow" in capsys.readouterr().err
    (tmp_path / "ci.yml").write_text(workflow(GOOD))
    (tmp_path / "package.yaml").write_text(PACKAGE)
    (tmp_path / "notes.txt").write_text("x")
    assert main([str(tmp_path)]) == 0
    assert "2 workflows, 0 violations" in capsys.readouterr().out
    (tmp_path / "bad.yml").write_text("on: push\n")
    assert main([str(tmp_path)]) == 1
    assert "::error::bad.yml: the jobs cannot be read" in capsys.readouterr().err


def test_this_repository():
    """The selftest of the cache saves on its own ref on purpose; nothing else breaks a rule."""
    files = {
        path.name: path.read_text() for path in (Path(__file__).parent.parent / ".github/workflows").iterdir()
    }
    found = check(files)
    assert len(found) == 1 and found[0].startswith("selftest-cache.yml:") and "'always'" in found[0]


def test_script_entry_point(tmp_path, monkeypatch):
    monkeypatch.setattr("sys.argv", ["workflow_policy.py", str(tmp_path)])
    with pytest.raises(SystemExit) as exit_info:
        runpy.run_path(workflow_policy.__file__, run_name="__main__")
    assert exit_info.value.code == 1
