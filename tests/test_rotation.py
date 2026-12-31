import io
import json
import runpy
import subprocess
import zipfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import rotation
from platform_targets import TargetError, parse_targets
from rotation import (
    Entry,
    Result,
    accepts,
    choose,
    late,
    main,
    parse_state,
    simulate,
    update,
    write_state,
)
from workflow_files import ROOT

NOW = datetime(2026, 12, 30, 3, 0, tzinfo=UTC)
REPOSITORY = "owner/suite"
WORKFLOW = ".github/workflows/platforms.yml"
PATTERN = "ci-tests-integration-platform-{id}-integration"


def targets(*entries):
    return parse_targets(json.dumps({"schema": 1, "targets": list(entries)}))


def target(name, interval=1, age=3, **other):
    return {"id": name, "interval_days": interval, "max_age_days": age, "method": "container"} | other


def ago(days, result="success", run=1):
    return Result(NOW - timedelta(days=days), run, 1, result, "container", "")


def ran(days, success=None, seen=90):
    """A target that ran `days` ago, and last passed `success` days ago (the same run by default)."""
    passed = days if success is None else success
    return Entry(
        NOW - timedelta(days=seen), ago(days, "success" if passed == days else "failure"), ago(passed)
    )


def new(seen=0):
    return Entry(NOW - timedelta(days=seen), None, None)


def chosen(matrix, state, budget=12):
    return [leg.target.id for leg in choose(matrix, state, NOW, budget)]


# Selection


def test_never_run_first_then_the_most_overdue_then_the_id():
    matrix = targets(
        target("two-weeks", 14, 60),
        target("week", 7, 60),
        target("day", 1, 60),
        target("b-new", 7, 60),
        target("a-new", 7, 60),
        target("other-week", 7, 60),
        target("not-due", 7, 60),
    )
    state = {
        "two-weeks": ran(21),
        "week": ran(14),
        "other-week": ran(14),
        "day": ran(3),
        "not-due": ran(6),
        "b-new": new(),
    }
    assert chosen(matrix, state) == ["a-new", "b-new", "day", "other-week", "week", "two-weeks"]
    assert chosen(matrix, state, 3) == ["a-new", "b-new", "day"]


def test_past_the_maximum_age_comes_before_anything_else():
    matrix = targets(target("new"), target("failing", 7, 10), target("day", 1, 60))
    state = {"failing": ran(1, success=10), "day": ran(20)}
    assert chosen(matrix, state, 1) == ["failing"]
    # The day before, its last run is newer than its interval.
    state["failing"] = ran(1, success=9)
    assert chosen(matrix, state) == ["new", "day"]


def test_a_run_a_little_earlier_than_yesterdays_still_counts_a_day():
    matrix = targets(target("day", 1, 3))
    state = {"day": Entry(NOW, ago(0.97), ago(0.97))}
    assert chosen(matrix, state) == ["day"]
    assert chosen(matrix, {"day": Entry(NOW, ago(0.1), ago(0.1))}) == []


def test_what_cannot_run_is_never_selected():
    matrix = targets(
        target("tv", method="real-device-only"),
        target("gone", method="not-available"),
        target("x", blocker="no"),
    )
    assert chosen(matrix, {}) == []


def test_reasons():
    matrix = targets(target("new"), target("old", 7, 10), target("due", 7, 60))
    legs = choose(matrix, {"old": ran(1, success=12), "due": ran(8)}, NOW, 12)
    assert [leg.reason for leg in legs] == [
        "no success for 12 days, the most is 10",
        "never run",
        "last run 8 days ago, every 7",
    ]


@pytest.mark.parametrize("field", ["interval_days", "max_age_days"])
def test_a_target_that_runs_needs_its_days(field):
    entry = target("a")
    del entry[field]
    with pytest.raises(TargetError, match=field):
        choose(targets(entry), {}, NOW, 12)
    assert choose(targets(entry | {"blocker": "x"}), {}, NOW, 12) == []


def test_the_interval_is_not_longer_than_the_maximum_age():
    with pytest.raises(TargetError, match="longer"):
        choose(targets(target("a", 8, 7)), {}, NOW, 12)


# The simulated calendar


def test_the_budget_is_enough():
    matrix = targets(
        *(target(f"daily-{n}", 1, 3) for n in range(3)), *(target(f"w{n}", 7, 14) for n in range(20))
    )
    assert simulate(matrix, 6) == []


def test_the_budget_is_not_enough():
    matrix = targets(*(target(f"t{n}", 1, 2) for n in range(7)))
    assert simulate(matrix, 3)
    assert simulate(matrix, 4) == []  # each every other night


def test_a_first_run_can_be_too_late():
    assert simulate(targets(*(target(f"t{n:02}", 30, 30) for n in range(31))), 1)
    assert simulate(targets(*(target(f"t{n:02}", 30, 30) for n in range(30))), 1) == []


def test_what_cannot_run_needs_no_budget():
    assert simulate(targets(target("a"), target("b", method="not-available")), 1) == []
    assert simulate(targets(target("b", method="not-available")), 1) == []


# The state


def test_state_round_trip():
    state = {"a": ran(3, success=5), "b": new()}
    assert parse_state(write_state(state)) == state


@pytest.mark.parametrize(
    "change",
    [
        lambda data: data.update(schema=2),
        lambda data: data.update(targets=[]),
        lambda data: data["targets"].update(a=1),
        lambda data: data["targets"]["a"].pop("first_seen"),
        lambda data: data["targets"]["a"].update(first_seen="yesterday"),
        lambda data: data["targets"]["a"].update(first_seen="2026-12-30T03:00:00"),
        lambda data: data["targets"]["a"].update(last_run=1),
        lambda data: data["targets"]["a"]["last_run"].pop("date"),
        lambda data: data["targets"]["a"]["last_run"].update(run="1"),
        lambda data: data["targets"]["a"]["last_run"].update(result=1),
    ],
)
def test_a_damaged_state_is_refused(change):
    data = json.loads(write_state({"a": ran(3)}))
    change(data)
    with pytest.raises(ValueError):
        parse_state(json.dumps(data))
    with pytest.raises(ValueError):
        parse_state("[]")


def test_update_keeps_the_last_success():
    before = {"a": ran(3), "b": ran(3), "c": ran(3)}
    after = update(before, {"a": ago(0, "failure", 9), "b": ago(0, run=9), "new": ago(0, "missing", 9)}, NOW)
    assert (after["a"].last_run.run, after["a"].last_success) == (9, ago(3))
    assert after["b"].last_success.run == after["b"].last_run.run == 9
    assert after["c"] == before["c"]
    assert after["new"] == Entry(NOW, ago(0, "missing", 9), None)
    assert before["a"].last_run == ago(3)


def test_update_ignores_an_older_result():
    before = {"a": ran(3)}
    assert update(before, {"a": ago(5, "failure")}, NOW) == before
    assert update({"a": ran(1, success=7)}, {"a": ago(5)}, NOW)["a"].last_success == ago(5)


def test_late():
    matrix = targets(
        target("ok", 1, 3), target("old", 1, 3), target("never", 1, 3), target("tv", method="not-available")
    )
    state = {"ok": ran(3), "old": ran(1, success=4), "never": Entry(NOW - timedelta(days=4), ago(0), None)}
    assert late(matrix, state, NOW) == ["old", "never"]
    assert late(matrix, {}, NOW) == []


# The run a state comes from

RUN = {
    "path": WORKFLOW,
    "head_branch": "main",
    "event": "schedule",
    "repository": {"full_name": REPOSITORY},
    "head_repository": {"full_name": REPOSITORY},
}


@pytest.mark.parametrize(
    ("change", "accepted"),
    [
        ({}, True),
        ({"event": "workflow_dispatch"}, True),
        ({"path": f"{WORKFLOW}@refs/heads/main"}, True),
        ({"event": "push"}, False),
        ({"event": "pull_request"}, False),
        ({"path": ".github/workflows/ci.yml"}, False),
        ({"head_branch": "feature"}, False),
        ({"repository": {"full_name": "other/suite"}}, False),
        ({"head_repository": {"full_name": "fork/suite"}}, False),
        ({"head_repository": None}, False),
    ],
)
def test_only_the_workflow_on_the_default_branch_is_believed(change, accepted):
    assert accepts(RUN | change, REPOSITORY, WORKFLOW, "main") is accepted


# The command, with a GitHub that answers from a table


def archive(files):
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as archived:
        for name, text in files.items():
            archived.writestr(name, text)
    return data.getvalue()


def results(outcome="success", tests=1, failures=0, versions=None):
    extra = f'<properties><property name="versions" value="{versions}"/></properties>' if versions else ""
    cases = "".join(
        f'<testcase name="t{n}">{"<failure/>" if n < failures else ""}</testcase>' for n in range(tests)
    )
    return archive(
        {
            "outcome.json": json.dumps(
                {"level": "integration", "id": "x", "outcome": outcome, "expected": []}
            ),
            "1-junit.xml": f'<testsuite name="s">{extra}{cases}</testsuite>',
        }
    )


class GitHub:
    def __init__(self):
        self.runs, self.artifacts, self.files, self.calls, self.broken = {}, [], {}, [], ()

    def add_run(self, number, days=1, **change):
        self.runs[number] = (
            RUN
            | {
                "id": number,
                "run_attempt": 1,
                "created_at": (NOW - timedelta(days=days)).isoformat(),
            }
            | change
        )

    def add(self, run, name, content, days=1, expired=False, repository=1, digest=""):
        number = len(self.artifacts) + 100
        self.artifacts.append(
            {
                "id": number,
                "name": name,
                "expired": expired,
                "digest": digest or None,
                "created_at": (NOW - timedelta(days=days)).isoformat(),
                "workflow_run": {
                    "id": run,
                    "repository_id": 1,
                    "head_repository_id": repository,
                    "head_branch": self.runs[run]["head_branch"],
                },
            }
        )
        self.files[number] = content

    def answer(self, url):
        path, _, query = url.removeprefix(f"repos/{REPOSITORY}").partition("?")
        parts = path.strip("/").split("/")
        if path == "":
            return [{"id": 1, "default_branch": "main"}]
        if path == "/actions/artifacts":
            assert "name=rotation-state" in query
            return [a for a in self.artifacts if a["name"] == "rotation-state"]
        if path.endswith("/zip"):
            return self.files[int(parts[2])]
        if path == "/actions/runs":
            wanted = dict(pair.split("=") for pair in query.split("&"))
            return [
                r
                for r in self.runs.values()
                if (r["event"], r["head_branch"]) == (wanted["event"], wanted["branch"])
                and r["created_at"][:10] >= wanted["created"].removeprefix("%3E%3D")
            ]
        if path.endswith("/artifacts"):
            return [a for a in self.artifacts if a["workflow_run"]["id"] == int(parts[2])]
        return [self.runs[int(parts[2])]]

    def __call__(self, command, stdout, check):
        assert command[:2] == ["gh", "api"] and not check
        url = command[2]
        self.calls.append(url)
        if any(part in url for part in self.broken):
            return subprocess.CompletedProcess(command, 1)
        found = self.answer(url)
        if isinstance(found, bytes):
            stdout.write(found)
        else:
            stdout.write("".join(json.dumps(entry) + "\n" for entry in found).encode())
        return subprocess.CompletedProcess(command, 0)


@pytest.fixture
def github(monkeypatch, tmp_path):
    for name, value in {
        "GITHUB_REPOSITORY": REPOSITORY,
        "GITHUB_WORKFLOW_REF": f"{REPOSITORY}/{WORKFLOW}@refs/heads/main",
        "GITHUB_RUN_ID": "50",
        "GITHUB_RUN_ATTEMPT": "2",
        "GITHUB_OUTPUT": str(tmp_path / "output"),
        "GITHUB_STEP_SUMMARY": str(tmp_path / "summary"),
    }.items():
        monkeypatch.setenv(name, value)
    monkeypatch.chdir(tmp_path)
    fake = GitHub()
    fake.add_run(50, days=0)
    return fake


def matrix_file(*entries):
    Path("matrix.json").write_text(json.dumps({"schema": 1, "targets": list(entries)}))


def command(github, *args):
    for name in ("output", "summary"):
        Path(name).write_text("")
    return main([*args[:1], "--targets", "matrix.json", *args[1:]], github, lambda seconds: None, NOW)


def output(name):
    return next(
        line.partition("=")[2]
        for line in Path("output").read_text().splitlines()
        if line.startswith(f"{name}=")
    )


def selected():
    return [leg["id"] for leg in json.loads(output("matrix"))["include"]]


def test_select_on_a_first_night(github):
    matrix_file(target("b"), target("a"), target("tv", method="real-device-only"))
    assert command(github, "select") == 0
    assert selected() == ["a", "b"] and output("source") == "none" and output("state-run") == ""
    summary = Path("summary").read_text()
    assert "| a | never run | `gh workflow run platforms.yml -f target=a` |" in summary


def test_select_reads_the_newest_state_it_can_believe(github):
    matrix_file(target("a", 7, 30), target("b", 7, 30))
    good = archive({"rotation-state.json": write_state({"a": ran(1), "b": ran(9)})})
    empty = archive({"rotation-state.json": write_state({})})
    github.add_run(1)
    github.add(1, "rotation-state", empty, days=5)
    github.add_run(2)
    github.add(2, "rotation-state", good, days=4)
    # Newer ones that must not count.
    for number, change in enumerate(
        (
            {"event": "push"},
            {"event": "pull_request", "head_branch": "x"},
            {"path": ".github/workflows/ci.yml"},
        ),
        start=3,
    ):
        github.add_run(number, **change)
        github.add(number, "rotation-state", empty, days=1)
    github.add_run(6)
    github.add(6, "rotation-state", empty, days=1, repository=2)
    github.add(6, "rotation-state", empty, days=1, expired=True)
    assert command(github, "select") == 0
    assert selected() == ["b"] and output("source") == "state" and output("state-run") == "2"
    # Branches and forks are left out without asking for their runs.
    assert not any(url.endswith(("/actions/runs/4", "/actions/runs/6")) for url in github.calls)


@pytest.mark.parametrize(
    "files", [{"rotation-state.json": "{"}, {"other": "x"}, {"rotation-state.json": "\udcff"}]
)
def test_a_damaged_state_is_passed_over(github, files, capsys):
    matrix_file(target("a", 7, 30))
    github.add_run(1)
    github.add(1, "rotation-state", archive({"rotation-state.json": write_state({"a": ran(1)})}), days=3)
    if "\udcff" in files.get("rotation-state.json", ""):
        files = {"rotation-state.json": b"\xff"}
    github.add(1, "rotation-state", archive(files), days=1)
    assert command(github, "select") == 0
    assert selected() == [] and "::warning::" in capsys.readouterr().out


def test_without_a_state_the_results_of_recent_runs_count(github):
    matrix_file(target("a", 7, 30), target("b", 7, 30), target("c", 7, 30), target("d", 7, 30))
    name = PATTERN.replace("{id}", "{}")
    github.add_run(1, days=3)
    github.add(1, name.format("a"), results(versions="qt 6.12"), days=3)
    github.add(1, name.format("b"), results("failure", failures=1), days=3)
    github.add(1, name.format("gone"), results(), days=3)
    github.add(1, name.format("d"), results(), days=3, expired=True)
    github.add(1, "files-a", b"", days=3)
    github.add_run(2, days=2, path=".github/workflows/ci.yml")
    github.add(2, name.format("c"), results(), days=2)
    github.add_run(3, days=20)
    github.add(3, name.format("c"), results(), days=20)
    assert command(github, "select") == 0
    assert selected() == ["c", "d"] and output("source") == "results" and output("state-run") == ""
    assert command(github, "record", "--planned", '{"include":[]}') == 0
    state = json.loads(Path("rotation-state.json").read_text())["targets"]
    assert state["a"]["last_success"]["versions"] == "qt 6.12"
    assert (state["b"]["last_run"]["result"], state["b"]["last_success"]) == ("failure", None)


@pytest.mark.parametrize(
    ("own", "source", "state_run", "passes"),
    [
        # A pull request: whatever the default branch has, now or while this runs, but not its own.
        ("false", "none", "", True),
        ("false", "results", "", True),
        ("false", "state", "49", True),
        ("false", "state", "50", False),
        # The default branch: the state this run has just kept, and nothing else.
        ("true", "state", "50", True),
        ("true", "state", "49", False),
        ("true", "results", "", False),
        ("true", "none", "", False),
        ("true", "", "", False),
    ],
)
def test_the_selftest_checks_whose_state_was_read(own, source, state_run, passes):
    lines = (ROOT / ".github/workflows/selftest-platforms.yml").read_text("utf-8").splitlines()
    step = lines[lines.index("      - name: Check whose state was read") :]
    script = [line.strip() for line in step[step.index("        run: |") + 1 :]]
    env = {"OWN": own, "SOURCE": source, "STATE_RUN": state_run, "GITHUB_RUN_ID": "50"}
    done = subprocess.run(["bash", "-e", "-c", "\n".join(script)], env=env, check=False)
    assert (done.returncode == 0) is passes


def test_versions_come_from_any_readable_file(tmp_path):
    (tmp_path / "1.xml").write_text("<broken")
    (tmp_path / "2.xml").write_text(
        '<testsuite><properties><property name="x" value="y"/></properties></testsuite>'
    )
    (tmp_path / "3.xml").write_text(
        f'<testsuite><property name="versions" value="{"q " * 400}"/></testsuite>'
    )
    assert rotation._versions(tmp_path) == ("q " * 400)[:300]


def test_an_api_that_does_not_answer_is_not_a_first_night(github, capsys):
    """Counting everything as never run would hide a target nobody tested for a long time."""
    matrix_file(target("a"))
    github.add_run(1)
    github.add(1, "rotation-state", b"", days=1)
    for broken in ("/actions/artifacts", "/actions/runs/1", "/zip"):
        github.broken = (broken,)
        assert command(github, "select") == 1
        assert "::error::" in capsys.readouterr().err


def test_select_one_target(github, capsys):
    matrix_file(target("a"), target("b"), target("tv", blocker="only by hand"))
    assert command(github, "select", "--target", "b") == 0
    assert selected() == ["b"] and github.calls == []
    assert command(github, "select", "--target", "tv") == 1
    assert "tv cannot run: only by hand" in capsys.readouterr().err
    assert command(github, "select", "--target", "x") == 1
    assert "'x' is not in the platform matrix" in capsys.readouterr().err


def test_select_nothing(github):
    matrix_file(target("tv", method="real-device-only"))
    assert command(github, "select", "--max-legs", "1") == 0
    assert output("legs") == "0"
    assert "No target is due." in Path("summary").read_text()


def planned(*names):
    return json.dumps({"include": [{"id": name} for name in names]})


def test_record(github):
    matrix_file(
        target("a", 7, 30, platform="Fedora | KDE"),
        target("b"),
        target("c"),
        target("none"),
        target("tv", method="real-device-only", evidence="2026-12-20 by hand"),
    )
    old = {"a": ran(7), "b": ran(2), "retired": ran(5)}
    github.add_run(1)
    github.add(1, "rotation-state", archive({"rotation-state.json": write_state(old)}), days=1)
    github.add(50, "ci-tests-integration-platform-a-integration", results("failure"), days=0.02)
    github.add(50, "ci-tests-integration-platform-a-integration", results(), days=0.01)  # the second attempt
    github.add(50, "ci-tests-integration-platform-b-integration", results(tests=0), days=0.01)
    github.add(50, "ci-tests-integration-platform-other-integration", results(), days=0.01)
    assert command(github, "record", "--planned", planned("a", "b", "c")) == 0
    state = json.loads(Path("rotation-state.json").read_text())["targets"]
    assert list(state) == ["a", "b", "c", "none"]
    assert state["a"]["last_run"] | {"date": ""} == {
        "date": "",
        "run": 50,
        "attempt": 2,
        "result": "success",
        "method": "container",
        "versions": "",
    }
    # A leg without a test, and one that left nothing.
    assert state["b"]["last_run"]["result"] == "failure" and state["b"]["last_success"]["run"] == 1
    assert state["c"]["last_run"]["result"] == "missing" and state["c"]["last_success"] is None
    assert state["none"]["last_run"] is None
    lines = Path("summary").read_text().splitlines()
    assert "| Fedora \\| KDE (a) | container | 2026-12-30 success | 2026-12-30 | 0 | 2027-01-06 |  |" in lines
    assert "| b | container | 2026-12-30 failure | 2026-12-28 | 2 | 2026-12-31 |  |" in lines
    assert "| none | container | – | – | – | now |  |" in lines
    tv = "| tv | real-device-only | – | – | – | – | real-device-only; 2026-12-20 by hand |"
    assert tv in lines
    assert any(line.startswith("| retired | retired | 2026-12-25 success | 2026-12-25 |") for line in lines)


def test_a_retired_target_is_listed_once(github):
    matrix_file(target("a"))
    github.add_run(1)
    github.add(1, "rotation-state", archive({"rotation-state.json": write_state({"x": new()})}), days=2)
    assert command(github, "record", "--planned", planned()) == 0
    assert "| x | retired | – | – |" in Path("summary").read_text()
    github.add(1, "rotation-state", archive({"rotation-state.json": Path("rotation-state.json").read_text()}))
    assert command(github, "record", "--planned", planned()) == 0
    assert "retired" not in Path("summary").read_text()


def test_a_target_nobody_tested_for_too_long_fails(github, capsys):
    matrix_file(target("a", 1, 3), target("b", 1, 3))
    github.add_run(1)
    old = archive({"rotation-state.json": write_state({"a": ran(4), "b": ran(4)})})
    github.add(1, "rotation-state", old, days=1)
    github.add(50, "ci-tests-integration-platform-a-integration", results(), days=0.01)
    github.add(50, "ci-tests-integration-platform-b-integration", results("failure"), days=0.01)
    assert command(github, "record", "--planned", planned("a", "b")) == 1
    error = capsys.readouterr().err
    assert "b has not passed for more than 3 days" in error and "a has" not in error
    # The state is written all the same: the next run goes on from it.
    assert json.loads(Path("rotation-state.json").read_text())["targets"]["a"]["last_success"]["run"] == 50


@pytest.mark.parametrize(
    "text", ["", "{", "[]", '{"include": 1}', '{"include": [1]}', '{"include": [{"id": 1}]}']
)
def test_record_needs_the_plan(github, text, capsys):
    matrix_file(target("a"))
    assert command(github, "record", "--planned", text) == 1
    assert "planned" in capsys.readouterr().err


def test_a_planned_target_must_exist(github, capsys):
    matrix_file(target("a"))
    assert command(github, "record", "--planned", planned("x")) == 1
    assert "'x' is not in the platform matrix" in capsys.readouterr().err


def test_check(github, capsys):
    matrix_file(*(target(f"t{n}", 1, 2) for n in range(7)))
    assert command(github, "check", "--max-legs", "4") == 0
    assert command(github, "check", "--max-legs", "3") == 1
    assert "max-legs 3 is not enough" in capsys.readouterr().err
    assert github.calls == []


def test_a_wrong_matrix_fails(github, capsys):
    Path("matrix.json").write_text("{")
    assert command(github, "check") == 1
    Path("matrix.json").unlink()
    assert command(github, "check") == 1
    assert capsys.readouterr().err.count("::error::") == 2
    with pytest.raises(SystemExit):
        command(github, "check", "--max-legs", "0")


def test_script_entry_point(github, monkeypatch):
    monkeypatch.setattr("sys.argv", ["rotation.py", "check", "--targets", "missing.json"])
    with pytest.raises(SystemExit) as exit_info:
        runpy.run_path(rotation.__file__, run_name="__main__")
    assert exit_info.value.code == 1
