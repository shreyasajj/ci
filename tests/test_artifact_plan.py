import runpy
import sys
from datetime import datetime
from pathlib import Path

import pytest
from artifact_plan import NO_TIME, Artifact, latest, main, parse_listing, plan

T = "2026-12-07T01:04:00Z"

LISTING = (
    f"10\tci-tests-unit-unit\t{T}\tfalse\n"
    f"11\tci-coverage-unit-unit\t{T}\tfalse\n"
    f"12\tci-tests-integration-integration\t{T}\tfalse\n"
    f"13\tci-lint-something\t{T}\tfalse\n"
)

# Plasma-Bigscreen-Suite/ha-bigscreen-bridge run 47726307000: attempt 1's integration level failed,
# "Re-run failed jobs" re-ran only it in attempt 2, and attempt 2's artifacts got lower ids than
# attempt 1's. The ids and times are from the jobs' upload logs.
RERUN_FAILED_JOBS = (
    "16019661852\tci-tests-unit-unit\t2026-12-07T01:03:40Z\tfalse\n"
    "16019397922\tci-coverage-unit-unit\t2026-12-07T01:03:41Z\tfalse\n"
    "16020200294\tci-tests-component-component\t2026-12-07T01:03:46Z\tfalse\n"
    "16019683514\tci-coverage-component-component\t2026-12-07T01:03:47Z\tfalse\n"
    "16020170735\tci-tests-integration-integration\t2026-12-07T01:04:00Z\tfalse\n"
    "16020100681\tci-coverage-integration-integration\t2026-12-07T01:04:01Z\tfalse\n"
    "16019969799\tci-tests-integration-integration\t2026-12-07T01:25:20Z\tfalse\n"
    "16020064376\tci-coverage-integration-integration\t2026-12-07T01:25:22Z\tfalse\n"
)


def at(time: str) -> datetime:
    return datetime.fromisoformat(time)


def test_parse_listing():
    listing = f"5\tci-tests-unit-a\t{T}\tfalse\n\n 6\tci-coverage-b \t2026-12-07T02:04:00+01:00\ttrue\n7\tother\t{T}\tfalse\n"
    assert parse_listing(listing) == [
        Artifact(5, "ci-tests-unit-a", at(T), False),
        Artifact(6, "ci-coverage-b", at(T), True),
    ]


def test_parse_listing_reads_a_missing_time_as_the_oldest():
    assert parse_listing("5\tci-tests-a\tnull\tfalse\n6\tci-tests-b\t\tfalse\n") == [
        Artifact(5, "ci-tests-a", NO_TIME, False),
        Artifact(6, "ci-tests-b", NO_TIME, False),
    ]


def test_parse_listing_ignores_unrelated_names_before_checking_them():
    assert parse_listing(f"5\tsome/odd\\name\t{T}\tfalse\n6\t..\t{T}\tfalse\n7\t\t{T}\tfalse\n") == []


@pytest.mark.parametrize(
    "line",
    [
        "5",
        "5\tci-tests-a",
        f"x\tci-tests-a\t{T}\tfalse",
        f"5\tci-tests-a\t{T}\tmaybe",
        f"5\tci-tests-a\tb\t{T}\tfalse",
        f"5\tci-tests-a/b\t{T}\tfalse",
        f"5\tci-coverage-a\\b\t{T}\tfalse",
        "5\tci-tests-a\tyesterday\tfalse",
        "5\tci-tests-a\t2026-12-07T01:04:00\tfalse",
    ],
)
def test_parse_listing_rejects(line):
    with pytest.raises(ValueError):
        parse_listing(line)


def test_latest_keeps_the_newest_artifact_of_each_name():
    artifacts = [
        Artifact(3, "a", at("2026-12-07T01:00:00Z"), False),
        Artifact(9, "b", at("2026-12-07T01:00:00Z"), False),
        Artifact(7, "a", at("2026-12-07T01:20:00Z"), False),
        Artifact(8, "a", at("2026-12-07T01:10:00Z"), False),
        Artifact(1, "a", at("2026-12-07T00:50:00Z"), False),
    ]
    assert {name: artifact.id for name, artifact in latest(artifacts).items()} == {"a": 7, "b": 9}


def test_latest_breaks_a_tie_of_times_by_the_higher_id_in_any_order():
    artifacts = [
        Artifact(4, "a", at(T), False),
        Artifact(6, "a", at(T), False),
        Artifact(5, "a", at(T), False),
    ]
    assert latest(artifacts)["a"].id == 6
    assert latest(artifacts[::-1])["a"].id == 6


def test_one_artifact_goes_into_its_own_folder():
    assert plan(parse_listing(LISTING), "ci-coverage-", "/w/cov") == (
        "11",
        "/w/cov/ci-coverage-unit-unit",
        ["ci-coverage-unit-unit"],
    )


def test_several_artifacts_share_the_folder_download_artifact_makes_per_name():
    assert plan(parse_listing(LISTING), "ci-tests-", "/w/tests") == (
        "10,12",
        "/w/tests",
        ["ci-tests-unit-unit", "ci-tests-integration-integration"],
    )


def test_no_artifact_means_no_download():
    assert plan(parse_listing(LISTING), "ci-nothing-", "/w/x") == ("", "/w/x", [])


def test_a_rerun_of_failed_jobs_combines_the_rerun_level_with_the_first_attempt():
    artifacts = parse_listing(RERUN_FAILED_JOBS)
    assert plan(artifacts, "ci-tests-", "/w/t") == (
        "16019661852,16019969799,16020200294",
        "/w/t",
        ["ci-tests-unit-unit", "ci-tests-integration-integration", "ci-tests-component-component"],
    )
    assert plan(artifacts, "ci-coverage-", "/w/c") == (
        "16019397922,16019683514,16020064376",
        "/w/c",
        ["ci-coverage-unit-unit", "ci-coverage-component-component", "ci-coverage-integration-integration"],
    )


def test_several_reruns_use_the_latest_attempt_whatever_the_ids():
    listing = (
        "300\tci-tests-unit-u\t2026-12-07T01:00:00Z\tfalse\n"
        "100\tci-tests-unit-u\t2026-12-07T01:30:00Z\tfalse\n"
        "200\tci-tests-unit-u\t2026-12-07T01:20:00Z\tfalse\n"
        "400\tci-tests-unit-u\t2026-12-07T01:10:00Z\tfalse\n"
    )
    assert plan(parse_listing(listing), "ci-tests-", "/w/t") == (
        "100",
        "/w/t/ci-tests-unit-u",
        ["ci-tests-unit-u"],
    )


def test_a_partial_rerun_takes_each_level_from_the_latest_attempt_that_made_it():
    # Attempt 1 ran a, b and c; attempt 2 re-ran b; attempt 3 re-ran c.
    listing = (
        "50\tci-tests-unit-a\t2026-12-07T01:00:00Z\tfalse\n"
        "60\tci-tests-unit-b\t2026-12-07T01:00:00Z\tfalse\n"
        "70\tci-tests-unit-c\t2026-12-07T01:00:00Z\tfalse\n"
        "20\tci-tests-unit-b\t2026-12-07T01:20:00Z\tfalse\n"
        "30\tci-tests-unit-c\t2026-12-07T01:20:00Z\tfalse\n"
        "10\tci-tests-unit-c\t2026-12-07T01:40:00Z\tfalse\n"
    )
    assert plan(parse_listing(listing), "ci-tests-", "/w/t") == (
        "10,20,50",
        "/w/t",
        ["ci-tests-unit-c", "ci-tests-unit-b", "ci-tests-unit-a"],
    )


def test_an_expired_latest_artifact_is_not_replaced_by_an_older_one():
    listing = (
        "5\tci-tests-unit-u\t2026-12-07T01:20:00Z\ttrue\n"
        "9\tci-tests-unit-u\t2026-12-07T01:00:00Z\tfalse\n"
        "3\tci-tests-unit-v\t2026-12-07T01:00:00Z\ttrue\n"
        "4\tci-tests-unit-v\t2026-12-07T01:20:00Z\tfalse\n"
    )
    assert plan(parse_listing(listing), "ci-tests-", "/w/t") == (
        "4",
        "/w/t/ci-tests-unit-v",
        ["ci-tests-unit-v"],
    )


def test_main_writes_outputs(tmp_path):
    listing = tmp_path / "listing.tsv"
    listing.write_text(LISTING, encoding="utf-8")
    out = tmp_path / "out"
    out.write_text("x=1\n", encoding="utf-8")
    args = ["--listing", str(listing), "--dir", "/w/r", "--output", str(out)]
    assert main(args) == 0
    assert out.read_text(encoding="utf-8") == (
        "x=1\n"
        "tests-ids=10,12\n"
        "tests-path=/w/r/tests\n"
        "tests-names<<CI_ARTIFACT_NAMES\n"
        "ci-tests-unit-unit\n"
        "ci-tests-integration-integration\n"
        "CI_ARTIFACT_NAMES\n"
        "coverage-ids=11\n"
        "coverage-path=/w/r/coverage-in/ci-coverage-unit-unit\n"
        "coverage-names<<CI_ARTIFACT_NAMES\n"
        "ci-coverage-unit-unit\n"
        "CI_ARTIFACT_NAMES\n"
    )


def test_main_defaults_to_github_output_else_stdout(tmp_path, capsys, monkeypatch):
    listing = tmp_path / "listing.tsv"
    listing.write_text("", encoding="utf-8")
    out = tmp_path / "out"
    monkeypatch.setenv("GITHUB_OUTPUT", str(out))
    assert main(["--listing", str(listing), "--dir", "/w"]) == 0
    expected = (
        "tests-ids=\ntests-path=/w/tests\ntests-names<<CI_ARTIFACT_NAMES\nCI_ARTIFACT_NAMES\n"
        "coverage-ids=\ncoverage-path=/w/coverage-in\ncoverage-names<<CI_ARTIFACT_NAMES\nCI_ARTIFACT_NAMES\n"
    )
    assert out.read_text(encoding="utf-8") == expected
    monkeypatch.delenv("GITHUB_OUTPUT")
    assert main(["--listing", str(listing), "--dir", "/w"]) == 0
    assert capsys.readouterr().out == expected


def test_main_fails_on_a_bad_listing(tmp_path, capsys):
    listing = tmp_path / "listing.tsv"
    listing.write_text("oops\n", encoding="utf-8")
    assert main(["--listing", str(listing), "--dir", "/w", "--output", str(tmp_path / "o")]) == 1
    assert "::error::artifact listing line 1" in capsys.readouterr().err
    assert not (tmp_path / "o").exists()


def test_main_warns_about_an_expired_latest_artifact(tmp_path, capsys):
    listing = tmp_path / "listing.tsv"
    listing.write_text(f"5\tci-tests-unit-u\t{T}\ttrue\n6\tci-tests-unit-v\t{T}\tfalse\n", encoding="utf-8")
    assert main(["--listing", str(listing), "--dir", "/w", "--output", str(tmp_path / "o")]) == 0
    assert capsys.readouterr().err == (
        "::warning::The latest ci-tests-unit-u artifact (id 5) has expired; it is not used.\n"
    )
    assert "tests-ids=6\n" in (tmp_path / "o").read_text(encoding="utf-8")


def test_runs_as_script(tmp_path, monkeypatch):
    script = Path(__file__).parent.parent / "scripts" / "artifact_plan.py"
    listing = tmp_path / "listing.tsv"
    listing.write_text("", encoding="utf-8")
    argv = [str(script), "--listing", str(listing), "--dir", "/w", "--output", str(tmp_path / "o")]
    monkeypatch.setattr(sys, "argv", argv)
    with pytest.raises(SystemExit) as exc:
        runpy.run_path(str(script), run_name="__main__")
    assert exc.value.code == 0
