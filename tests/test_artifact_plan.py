import runpy
import sys
from pathlib import Path

import pytest
from artifact_plan import latest, main, parse_listing, plan

LISTING = (
    "10\tci-tests-unit-unit\n"
    "11\tci-coverage-unit-unit\n"
    "12\tci-tests-integration-integration\n"
    "13\tci-lint-something\n"
)


def test_parse_listing():
    listing = "5\tci-tests-unit-a\n\n 6\tci-coverage-b \n7\tother\n"
    assert parse_listing(listing) == [(5, "ci-tests-unit-a"), (6, "ci-coverage-b")]


def test_parse_listing_ignores_unrelated_names_before_checking_them():
    assert parse_listing("5\tsome/odd\\name\n6\t..\n7\t\n") == []


@pytest.mark.parametrize(
    "line", ["5", "x\tci-tests-a", "5\tci-tests-a/b", "5\tci-coverage-a\\b", "5\tci-tests-a\tb"]
)
def test_parse_listing_rejects(line):
    with pytest.raises(ValueError):
        parse_listing(line)


def test_latest_keeps_the_newest_artifact_of_each_name():
    assert latest([(3, "a"), (9, "b"), (7, "a"), (1, "a")]) == {"a": 7, "b": 9}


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


def test_reruns_download_only_the_latest_attempt():
    listing = parse_listing("4\tci-tests-unit-u\n8\tci-tests-unit-u\n")
    assert plan(listing, "ci-tests-", "/w/t") == ("8", "/w/t/ci-tests-unit-u", ["ci-tests-unit-u"])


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


def test_runs_as_script(tmp_path, monkeypatch):
    script = Path(__file__).parent.parent / "scripts" / "artifact_plan.py"
    listing = tmp_path / "listing.tsv"
    listing.write_text("", encoding="utf-8")
    argv = [str(script), "--listing", str(listing), "--dir", "/w", "--output", str(tmp_path / "o")]
    monkeypatch.setattr(sys, "argv", argv)
    with pytest.raises(SystemExit) as exc:
        runpy.run_path(str(script), run_name="__main__")
    assert exc.value.code == 0
