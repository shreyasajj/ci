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


# The required report


def ci(needs="[ci]", condition="    if: always()\n", extra="", on=None, **files):
    text = f"""  ci:
    uses: {SHARED}/cpp.yml@latest
    with:
      unit: sh run.sh
  report:
    needs: {needs}
{condition}    uses: {SHARED}/report.yml@latest
{extra}"""
    text = workflow(text) if on is None else workflow(text, on=on)
    return check({"ci.yml": text} | {f"{name}.yml": other for name, other in files.items()})


@pytest.mark.parametrize(
    "on",
    [
        "  pull_request:\n    paths: [src/**]\n",
        "  pull_request:\n    paths:\n      - src/**\n",
        "  push:\n    branches: [main]\n    paths-ignore: ['**.md']\n",
        "  pull_request: {paths: [src/**]}\n",
        "  pull_request:\n    'paths': [src/**]\n",
    ],
)
def test_no_path_filter_on_a_workflow_with_a_report(on):
    found = ci(on=on)
    assert len(found) == 1 and "path filter" in found[0]
    # Another workflow may have one.
    other = workflow(job("a", "run: true"), on=on)
    assert ci(other=other) == []


def test_a_path_filter_in_one_line():
    text = workflow(job("report", "run: true", extra="    if: always()\n"))
    text = text.replace(
        "on:\n  push:\n    branches: [main]\n  pull_request:\n", "on: {pull_request: {paths: [a]}}\n"
    )
    found = check({"ci.yml": text})
    assert len(found) == 1 and "path filter" in found[0]


def test_an_input_named_paths_is_no_filter():
    on = "  pull_request:\n  workflow_dispatch:\n    inputs:\n      paths:\n        type: string\n"
    assert ci(on=on) == []


@pytest.mark.parametrize(
    ("step", "message"),
    [
        ("continue-on-error: true\n        run: make", "continue-on-error"),
        ("continue-on-error: ${{ matrix.x }}\n        run: make", "continue-on-error"),
        ("run: make || true", "hides a failure"),
        ("run: make ||true; x", "hides a failure"),
        ("run: |\n          make || :\n          x", "hides a failure"),
        ("run: (make || true) | tee log", "hides a failure"),
    ],
)
def test_no_hidden_failure_in_a_required_job(step, message):
    for name, needs in (("tests", "[ci, tests]"), ("first", "[ci, second]")):
        second = f"  second:\n    needs: first\n    uses: {SHARED}/secret-scan.yml@latest\n"
        found = ci(needs, extra=job(name, step) + second)
        assert len(found) == 1 and message in found[0] and f"job {name}" in found[0], found
    # A job the report does not wait for, and another workflow.
    assert ci(extra=job("other", step), nightly=workflow(job("x", step))) == []


def test_no_hidden_failure_of_a_whole_job():
    found = ci("[ci, x]", extra=job("x", "run: true", extra="    continue-on-error: true\n"))
    assert len(found) == 1 and "continue-on-error" in found[0]
    assert ci("[ci, x]", extra=job("x", "run: true", extra="    continue-on-error: false\n")) == []


def test_what_does_not_hide_a_failure():
    steps = (
        "run: test -e a || truestory",
        "run: echo ${{ inputs.x || true }}",
        "run: a || b # || true",
        "run: true",
        "continue-on-error: false\n        run: make",
    )
    assert ci("[ci, x]", extra=job("x", *steps)) == []


def test_a_workflow_a_required_job_calls():
    call = "  package:\n    uses: ./.github/workflows/files.yml\n"
    called = workflow(job("a", "run: make || true"), on="  workflow_call:\n")
    found = ci("[ci, package]", extra=call, files=called)
    assert len(found) == 1 and found[0].startswith("files.yml:")
    assert ci(extra=call, files=called) == []


@pytest.mark.parametrize(
    "condition",
    [
        "",
        "    if: success()\n",
        "    if: ${{ !cancelled() }}\n",
        "    if: always() && github.event_name == 'push'\n",
        "    if: >-\n      always()\n      && github.actor != 'x'\n",
    ],
)
def test_the_report_always_runs(condition):
    found = ci(condition=condition)
    assert len(found) == 1 and "if: always()" in found[0]


@pytest.mark.parametrize(
    "condition",
    [
        "    if: ${{ always() }}\n",
        "    if: >-\n      always()\n",
        '    if: "always()"\n',
        "    if: ${{always()}}\n",
    ],
)
def test_ways_to_say_always(condition):
    assert ci(condition=condition) == []


def test_a_condition_of_a_step_is_not_the_reports():
    text = job("report", "if: always()\n        run: true")
    found = check({"ci.yml": workflow(text)})
    assert len(found) == 1 and "if: always()" in found[0]


LEVEL = "uses: shreyasajj/ci/actions/test-level@latest\n        with:\n          level: unit"


@pytest.mark.parametrize(
    "text",
    [
        f"  other:\n    uses: {SHARED}/python.yml@latest\n",
        f"  other:\n    uses: {SHARED}/node.yml@{SHA} # v1\n",
        f'  other:\n    uses: "{SHARED}/gradle.yml@latest"\n',
        job("other", LEVEL),
        "  other:\n    uses: ./.github/workflows/cross.yml\n",
    ],
)
def test_the_report_needs_every_job_with_tests(text):
    cross = workflow(job("cases", LEVEL), on="  workflow_call:\n")
    found = ci(extra=text, cross=cross)
    assert len(found) == 1 and "does not need other" in found[0]
    for needs in (
        "[ci, other]",
        "\n      - ci\n      - other",
        "\n    - other\n    - ci",
        "[ci,\n      other]",
    ):
        assert ci(needs, extra=text, cross=cross) == [], needs
    # After the report there is nothing to need.
    after = text.replace("  other:\n", "  other:\n    needs: build\n")
    assert ci(extra=job("build", "run: true", extra="    needs: report\n") + after, cross=cross) == []


def test_a_single_need_and_none():
    assert ci("ci") == []
    text = f"  report:\n    if: always()\n    uses: {SHARED}/report.yml@latest\n"
    assert check({"ci.yml": workflow(text)}) == []


# What is released comes from the job build


def test_release_artifacts_are_built_by_build():
    upload = f"uses: actions/upload-artifact@{SHA}\n        with:\n          name: release-x"
    assert problems(job("build", upload)) == []
    for name in ("package", "assets"):
        found = problems(job(name, upload))
        assert len(found) == 1 and f"job {name} uploads release-x" in found[0]


def test_release_artifacts_through_a_workflow_of_the_repository():
    call = "    uses: ./.github/workflows/package.yml\n    with:\n      artifact: release-files\n"
    assert problems(f"  build:\n{call}", package=PACKAGE) == []
    found = problems(f"  package:\n{call}", package=PACKAGE)
    assert len(found) == 1 and "job package uploads release-files" in found[0]
    fixed = PACKAGE.replace("${{ inputs.artifact }}", "release-fixed")
    assert problems(f"  build:\n{call}", package=fixed) == []
    both = f"  build:\n{call}  package:\n{call.replace('release-', 'package-')}"
    found = problems(both, package=fixed)
    assert len(found) == 1 and found[0].startswith("package.yml:") and "job files uploads" in found[0]


MANUAL = "    if: github.event_name == 'workflow_dispatch'\n"
PUSH = "    if: github.event_name == 'push' && github.ref_name == 'main'\n"


@pytest.mark.parametrize(
    ("dry", "version", "publish", "allowed"),
    [
        # A trial of the release build, in runs that never publish.
        (MANUAL, PUSH, "    if: needs.version.outputs.release == 'true'\n", True),
        ("    if: ${{ github.event_name == 'workflow_dispatch' && inputs.x }}\n", PUSH, "", True),
        (MANUAL, "", PUSH, True),
        (MANUAL, "", PUSH.replace("if: ", "if: always() && "), True),
        # Runs that may publish too.
        ("", PUSH, "", False),
        (PUSH, PUSH, "", False),
        (MANUAL, "", "", False),
        (MANUAL, MANUAL, "", False),
        # Conditions that do not limit the event, or a publish that a skipped job does not stop.
        (MANUAL.replace("\n", " || inputs.x\n"), PUSH, "", False),
        (
            "    if: ${{ !(inputs.x && github.event_name == 'workflow_dispatch' && inputs.y) }}\n",
            PUSH,
            "",
            False,
        ),
        (MANUAL, PUSH, "    if: always()\n", False),
        (MANUAL, PUSH, "    if: ${{ !cancelled() }}\n", False),
    ],
)
def test_a_dry_run_that_can_never_publish(dry, version, publish, allowed):
    upload = f"uses: actions/upload-artifact@{SHA}\n        with:\n          name: release-dry-run"
    text = (
        job("version", "run: make version", extra=version)
        + job("trial", upload, extra=dry)
        + job("build", "run: make", extra="    needs: version\n")
        + job("publish", "run: make publish", extra=f"    needs: [build, version]\n{publish}")
    )
    found = problems(text)
    assert len(found) == (0 if allowed else 1)
    assert all("job trial uploads release-dry-run" in problem for problem in found)


def test_a_dry_run_without_a_publish_job_to_compare_with():
    upload = f"uses: actions/upload-artifact@{SHA}\n        with:\n          name: release-x"
    assert len(problems(job("trial", upload, extra=MANUAL))) == 1


def test_the_caller_templates():
    templates = Path(__file__).parent.parent / "templates/callers"
    for path in templates.iterdir():
        found = check({path.name: path.read_text()})
        assert [problem for problem in found if "pull_request_target" not in problem] == [], path.name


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
    """Two selftests break a rule on purpose: the cache's saves on its own ref, and the one of
    release-artifacts uploads some without a build. Neither releases anything."""
    files = {
        path.name: path.read_text() for path in (Path(__file__).parent.parent / ".github/workflows").iterdir()
    }
    found = check(files)
    assert [(problem.split(":")[0], problem.split(" ")[1]) for problem in found] == [
        ("selftest-cache.yml", "cache-save"),
        ("selftest-single.yml", "job"),
        ("selftest-single.yml", "job"),
    ]


def test_script_entry_point(tmp_path, monkeypatch):
    monkeypatch.setattr("sys.argv", ["workflow_policy.py", str(tmp_path)])
    with pytest.raises(SystemExit) as exit_info:
        runpy.run_path(workflow_policy.__file__, run_name="__main__")
    assert exit_info.value.code == 1
