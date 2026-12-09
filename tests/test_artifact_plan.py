import hashlib
import io
import runpy
import subprocess
import sys
import zipfile
from datetime import datetime
from pathlib import Path

import pytest
from artifact_plan import NO_TIME, RETRY_DELAYS, Artifact, download, latest, main, parse_listing, plan

T = "2026-12-07T01:04:00Z"

LISTING = (
    f"10\tci-tests-unit-unit\t{T}\tfalse\tnull\n"
    f"11\tci-coverage-unit-unit\t{T}\tfalse\tnull\n"
    f"12\tci-tests-integration-integration\t{T}\tfalse\tnull\n"
    f"13\tci-lint-something\t{T}\tfalse\tnull\n"
)

# Plasma-Bigscreen-Suite/ha-bigscreen-bridge run 47726307000: attempt 1's integration level failed,
# "Re-run failed jobs" re-ran only it in attempt 2, and attempt 2's artifacts got lower ids than
# attempt 1's. The ids and times are from the jobs' upload logs.
RERUN_FAILED_JOBS = (
    "16019661852\tci-tests-unit-unit\t2026-12-07T01:03:40Z\tfalse\tnull\n"
    "16019397922\tci-coverage-unit-unit\t2026-12-07T01:03:41Z\tfalse\tnull\n"
    "16020200294\tci-tests-component-component\t2026-12-07T01:03:46Z\tfalse\tnull\n"
    "16019683514\tci-coverage-component-component\t2026-12-07T01:03:47Z\tfalse\tnull\n"
    "16020170735\tci-tests-integration-integration\t2026-12-07T01:04:00Z\tfalse\tnull\n"
    "16020100681\tci-coverage-integration-integration\t2026-12-07T01:04:01Z\tfalse\tnull\n"
    "16019969799\tci-tests-integration-integration\t2026-12-07T01:25:20Z\tfalse\tnull\n"
    "16020064376\tci-coverage-integration-integration\t2026-12-07T01:25:22Z\tfalse\tnull\n"
)


def at(time: str) -> datetime:
    return datetime.fromisoformat(time)


def ids(artifacts: list[Artifact]) -> list[tuple[int, str]]:
    return [(artifact.id, artifact.name) for artifact in artifacts]


def test_parse_listing():
    listing = (
        f"5\tci-tests-unit-a\t{T}\tfalse\tsha256:ab\n\n"
        " 6\tci-coverage-b \t2026-12-07T02:04:00+01:00\ttrue\tnull\n"
        f"7\tother\t{T}\tfalse\tnull\n"
    )
    assert parse_listing(listing) == [
        Artifact(5, "ci-tests-unit-a", at(T), False, "sha256:ab"),
        Artifact(6, "ci-coverage-b", at(T), True, ""),
    ]


def test_parse_listing_reads_a_missing_time_as_the_oldest():
    assert parse_listing("5\tci-tests-a\tnull\tfalse\tnull\n6\tci-tests-b\t\tfalse\tnull\n") == [
        Artifact(5, "ci-tests-a", NO_TIME, False),
        Artifact(6, "ci-tests-b", NO_TIME, False),
    ]


def test_parse_listing_ignores_unrelated_names_before_checking_them():
    listing = f"5\tsome/odd\\name\t{T}\tfalse\tnull\n6\t..\t{T}\tfalse\tnull\n7\t\t{T}\tfalse\tnull\n"
    assert parse_listing(listing) == []


@pytest.mark.parametrize(
    "line",
    [
        "5",
        f"5\tci-tests-a\t{T}\tfalse",
        f"x\tci-tests-a\t{T}\tfalse\tnull",
        f"5\tci-tests-a\t{T}\tmaybe\tnull",
        f"5\tci-tests-a\tb\t{T}\tfalse\tnull",
        f"5\tci-tests-a/b\t{T}\tfalse\tnull",
        f"5\tci-coverage-a\\b\t{T}\tfalse\tnull",
        "5\tci-tests-a\tyesterday\tfalse\tnull",
        "5\tci-tests-a\t2026-12-07T01:04:00\tfalse\tnull",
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


def test_plan_picks_the_names_of_a_kind_by_id():
    artifacts = parse_listing(LISTING)
    assert ids(plan(artifacts, "ci-tests-")) == [
        (10, "ci-tests-unit-unit"),
        (12, "ci-tests-integration-integration"),
    ]
    assert ids(plan(artifacts, "ci-coverage-")) == [(11, "ci-coverage-unit-unit")]
    assert plan(artifacts, "ci-nothing-") == []


def test_a_rerun_of_failed_jobs_combines_the_rerun_level_with_the_first_attempt():
    artifacts = parse_listing(RERUN_FAILED_JOBS)
    assert ids(plan(artifacts, "ci-tests-")) == [
        (16019661852, "ci-tests-unit-unit"),
        (16019969799, "ci-tests-integration-integration"),
        (16020200294, "ci-tests-component-component"),
    ]
    assert ids(plan(artifacts, "ci-coverage-")) == [
        (16019397922, "ci-coverage-unit-unit"),
        (16019683514, "ci-coverage-component-component"),
        (16020064376, "ci-coverage-integration-integration"),
    ]


def test_several_reruns_use_the_latest_attempt_whatever_the_ids():
    listing = (
        "300\tci-tests-unit-u\t2026-12-07T01:00:00Z\tfalse\tnull\n"
        "100\tci-tests-unit-u\t2026-12-07T01:30:00Z\tfalse\tnull\n"
        "200\tci-tests-unit-u\t2026-12-07T01:20:00Z\tfalse\tnull\n"
        "400\tci-tests-unit-u\t2026-12-07T01:10:00Z\tfalse\tnull\n"
    )
    assert ids(plan(parse_listing(listing), "ci-tests-")) == [(100, "ci-tests-unit-u")]


def test_a_partial_rerun_takes_each_level_from_the_latest_attempt_that_made_it():
    # Attempt 1 ran a, b and c; attempt 2 re-ran b and c; attempt 3 re-ran c.
    listing = (
        "50\tci-tests-unit-a\t2026-12-07T01:00:00Z\tfalse\tnull\n"
        "60\tci-tests-unit-b\t2026-12-07T01:00:00Z\tfalse\tnull\n"
        "70\tci-tests-unit-c\t2026-12-07T01:00:00Z\tfalse\tnull\n"
        "20\tci-tests-unit-b\t2026-12-07T01:20:00Z\tfalse\tnull\n"
        "30\tci-tests-unit-c\t2026-12-07T01:20:00Z\tfalse\tnull\n"
        "10\tci-tests-unit-c\t2026-12-07T01:40:00Z\tfalse\tnull\n"
    )
    assert ids(plan(parse_listing(listing), "ci-tests-")) == [
        (10, "ci-tests-unit-c"),
        (20, "ci-tests-unit-b"),
        (50, "ci-tests-unit-a"),
    ]


def test_an_expired_latest_artifact_is_not_replaced_by_an_older_one():
    listing = (
        "5\tci-tests-unit-u\t2026-12-07T01:20:00Z\ttrue\tnull\n"
        "9\tci-tests-unit-u\t2026-12-07T01:00:00Z\tfalse\tnull\n"
        "3\tci-tests-unit-v\t2026-12-07T01:00:00Z\ttrue\tnull\n"
        "4\tci-tests-unit-v\t2026-12-07T01:20:00Z\tfalse\tnull\n"
    )
    assert ids(plan(parse_listing(listing), "ci-tests-")) == [(4, "ci-tests-unit-v")]


def zipped(files: dict[str, str]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, text in files.items():
            archive.writestr(name, text)
    return buffer.getvalue()


def sha256(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


class FakeGh:
    """Stands in for `gh api repos/<repo>/actions/artifacts/<id>/zip`."""

    def __init__(self, archives: dict[int, bytes], failures: dict[int, int] | None = None):
        self.archives = archives
        self.failures = dict(failures or {})
        self.calls: list[list[str]] = []

    def __call__(self, command, stdout, check):
        assert check is False
        self.calls.append(command)
        artifact_id = int(command[2].split("/")[-2])
        if self.failures.get(artifact_id):
            self.failures[artifact_id] -= 1
            stdout.write(b'{"message":"Server Error"}')
            return subprocess.CompletedProcess(command, 1)
        if artifact_id not in self.archives:
            return subprocess.CompletedProcess(command, 1)
        stdout.write(self.archives[artifact_id])
        return subprocess.CompletedProcess(command, 0)


def test_download_extracts_the_artifact_into_its_own_folder(tmp_path):
    data = zipped({"1-junit.xml": "<testsuites/>", "outcome.json": "{}"})
    gh = FakeGh({7: data})
    assert (
        download("o/r", Artifact(7, "ci-tests-unit-u", at(T), False, sha256(data)), str(tmp_path), gh) == ""
    )
    assert gh.calls == [["gh", "api", "repos/o/r/actions/artifacts/7/zip"]]
    assert sorted(p.name for p in (tmp_path / "ci-tests-unit-u").iterdir()) == ["1-junit.xml", "outcome.json"]


def test_download_without_a_digest_skips_the_check(tmp_path):
    gh = FakeGh({7: zipped({"a.xml": "x"})})
    assert download("o/r", Artifact(7, "ci-tests-unit-u", at(T), False), str(tmp_path), gh) == ""
    assert (tmp_path / "ci-tests-unit-u" / "a.xml").read_text() == "x"


def test_download_retries_a_failed_request(tmp_path, capsys):
    data = zipped({"a.xml": "x"})
    gh = FakeGh({7: data}, failures={7: 2})
    slept: list[float] = []
    artifact = Artifact(7, "ci-tests-unit-u", at(T), False, sha256(data))
    assert download("o/r", artifact, str(tmp_path), gh, slept.append) == ""
    assert len(gh.calls) == 3 and slept == [2, 5]
    assert (tmp_path / "ci-tests-unit-u" / "a.xml").read_text() == "x"
    assert capsys.readouterr().err == (
        "::warning::gh api repos/o/r/actions/artifacts/7/zip failed; trying again in 2s\n"
        "::warning::gh api repos/o/r/actions/artifacts/7/zip failed; trying again in 5s\n"
    )


def test_download_gives_up_after_the_last_retry(tmp_path):
    gh = FakeGh({7: zipped({"a.xml": "x"})}, failures={7: len(RETRY_DELAYS) + 1})
    slept: list[float] = []
    artifact = Artifact(7, "ci-tests-unit-u", at(T), False)
    assert download("o/r", artifact, str(tmp_path), gh, slept.append) == (
        "could not download artifact 'ci-tests-unit-u' (id 7)"
    )
    assert len(gh.calls) == len(RETRY_DELAYS) + 1 and slept == list(RETRY_DELAYS)
    assert list(tmp_path.iterdir()) == []


def test_download_failures_leave_no_folder(tmp_path):
    good = zipped({"a.xml": "x"})
    gh = FakeGh({1: good, 2: b"not a zip", 3: zipped({"../escape.xml": "x"}), 4: zipped({"/abs.xml": "x"})})

    def fetch(artifact_id: int, digest: str = "") -> str:
        return download(
            "o/r",
            Artifact(artifact_id, f"ci-tests-unit-{artifact_id}", at(T), False, digest),
            str(tmp_path),
            gh,
            lambda _: None,
        )

    assert fetch(9) == "could not download artifact 'ci-tests-unit-9' (id 9)"
    assert fetch(1, "sha256:00") == (
        f"artifact 'ci-tests-unit-1' (id 1) has digest {sha256(good)}, the run lists sha256:00"
    )
    assert fetch(2) == "artifact 'ci-tests-unit-2' (id 2) is not a zip archive"
    assert fetch(3) == "artifact 'ci-tests-unit-3' (id 3) holds '../escape.xml', a path outside its folder"
    assert fetch(4) == "artifact 'ci-tests-unit-4' (id 4) holds '/abs.xml', a path outside its folder"
    assert list(tmp_path.iterdir()) == []


def test_main_writes_outputs(tmp_path, capsys):
    listing = tmp_path / "listing.tsv"
    listing.write_text(LISTING, encoding="utf-8")
    out = tmp_path / "out"
    out.write_text("x=1\n", encoding="utf-8")
    args = ["--listing", str(listing), "--dir", "/w/r", "--output", str(out)]
    assert main(args) == 0
    assert out.read_text(encoding="utf-8") == (
        "x=1\n"
        "tests-names<<CI_ARTIFACT_NAMES\n"
        "ci-tests-unit-unit\n"
        "ci-tests-integration-integration\n"
        "CI_ARTIFACT_NAMES\n"
        "coverage-names<<CI_ARTIFACT_NAMES\n"
        "ci-coverage-unit-unit\n"
        "CI_ARTIFACT_NAMES\n"
    )
    assert capsys.readouterr().out == (
        "ci-tests-unit-unit: id 10, created 2026-12-07T01:04:00+00:00\n"
        "ci-tests-integration-integration: id 12, created 2026-12-07T01:04:00+00:00\n"
        "ci-coverage-unit-unit: id 11, created 2026-12-07T01:04:00+00:00\n"
    )


def test_main_downloads_the_latest_attempt_and_reports_failures(tmp_path, capsys):
    data = zipped({"1-junit.xml": "<testsuites/>"})
    listing = tmp_path / "listing.tsv"
    listing.write_text(
        f"20\tci-tests-unit-u\t2026-12-07T01:00:00Z\tfalse\t{sha256(b'old')}\n"
        f"10\tci-tests-unit-u\t2026-12-07T01:30:00Z\tfalse\t{sha256(data)}\n"
        f"11\tci-coverage-unit-u\t2026-12-07T01:30:00Z\tfalse\tnull\n",
        encoding="utf-8",
    )
    gh = FakeGh({10: data})
    args = [
        "--listing",
        str(listing),
        "--dir",
        str(tmp_path / "r"),
        "--download",
        "o/r",
        "--output",
        str(tmp_path / "o"),
    ]
    assert main(args, gh, lambda _: None) == 0
    assert [call[2] for call in gh.calls] == ["repos/o/r/actions/artifacts/10/zip"] + [
        "repos/o/r/actions/artifacts/11/zip"
    ] * (len(RETRY_DELAYS) + 1)
    assert (tmp_path / "r" / "tests" / "ci-tests-unit-u" / "1-junit.xml").is_file()
    assert not (tmp_path / "r" / "coverage-in").exists()
    assert capsys.readouterr().err.splitlines()[-1] == (
        "::error::could not download artifact 'ci-coverage-unit-u' (id 11)"
    )
    assert "ci-coverage-unit-u\n" in (tmp_path / "o").read_text(encoding="utf-8")


def test_main_defaults_to_github_output_else_stdout(tmp_path, capsys, monkeypatch):
    listing = tmp_path / "listing.tsv"
    listing.write_text("", encoding="utf-8")
    out = tmp_path / "out"
    monkeypatch.setenv("GITHUB_OUTPUT", str(out))
    assert main(["--listing", str(listing), "--dir", "/w"]) == 0
    expected = "tests-names<<CI_ARTIFACT_NAMES\nCI_ARTIFACT_NAMES\ncoverage-names<<CI_ARTIFACT_NAMES\nCI_ARTIFACT_NAMES\n"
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
    listing.write_text(
        f"5\tci-tests-unit-u\t{T}\ttrue\tnull\n6\tci-tests-unit-v\t{T}\tfalse\tnull\n", encoding="utf-8"
    )
    assert main(["--listing", str(listing), "--dir", "/w", "--output", str(tmp_path / "o")]) == 0
    assert capsys.readouterr().err == (
        "::warning::The latest ci-tests-unit-u artifact (id 5) has expired; it is not used.\n"
    )
    assert "ci-tests-unit-v\nCI_ARTIFACT_NAMES" in (tmp_path / "o").read_text(encoding="utf-8")


def test_runs_as_script(tmp_path, monkeypatch):
    script = Path(__file__).parent.parent / "scripts" / "artifact_plan.py"
    listing = tmp_path / "listing.tsv"
    listing.write_text("", encoding="utf-8")
    argv = [str(script), "--listing", str(listing), "--dir", "/w", "--output", str(tmp_path / "o")]
    monkeypatch.setattr(sys, "argv", argv)
    with pytest.raises(SystemExit) as exc:
        runpy.run_path(str(script), run_name="__main__")
    assert exc.value.code == 0
