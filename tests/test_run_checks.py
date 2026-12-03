import pytest
import run_checks
from run_checks import Check, CheckResult, parse_checks, render, run_check


def test_parse_checks_splits_on_first_colon_space():
    checks = parse_checks("# comment\n\nruff: ruff check . --select E:1\n")
    assert checks == [Check("ruff", "ruff check . --select E:1")]


def test_parse_rejects_duplicates():
    with pytest.raises(ValueError):
        parse_checks("a: true\na: false")


def test_parse_rejects_empty_name():
    with pytest.raises(ValueError):
        parse_checks(": true")


def test_every_check_runs_after_a_failure(tmp_path, monkeypatch, capsys):
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    code = run_checks.main(
        ["--title", "Lint", "--checks", "fail: exit 3\nok: echo hi", "--cwd", str(tmp_path)]
    )
    out = capsys.readouterr().out
    assert code == 1
    assert "::group::fail" in out and "::endgroup::" in out
    assert "| fail | ❌ failed |" in out
    assert "| ok | ✅ passed |" in out


def test_pipefail(tmp_path):
    result = run_check(Check("p", "false | true"), tmp_path, tmp_path)
    assert result.outcome == "failure"


def test_run_check_logs_output(tmp_path):
    result = run_check(Check("ok", "echo hi"), tmp_path, tmp_path)
    assert result.outcome == "success"
    assert result.log.read_text() == "hi\n"


def test_render_failed_output_in_details(tmp_path):
    log = tmp_path / "a.log"
    log.write_text("boom\nline2\n")
    ok = tmp_path / "b.log"
    ok.write_text("fine\n")
    out = render("Lint", [CheckResult("a", "failure", log), CheckResult("b", "success", ok)])
    assert out.startswith("## Lint\n\n| Check | Result |\n|---|---|\n")
    assert "| a | ❌ failed |" in out
    assert "| b | ✅ passed |" in out
    assert "### Output of the failed checks" in out
    assert "<details><summary>a (2 lines of output)</summary>" in out
    assert "boom" in out and "fine" not in out


def test_output_with_backticks_and_html_is_contained(tmp_path):
    log = tmp_path / "a.log"
    log.write_text("x\n```\n</details>\ny\n")
    out = render("Lint", [CheckResult("a", "failure", log)])
    assert "````\nx\n```\n</details>\ny" in out
    assert out.index("</details>\ny") < out.rindex("</details>")


def test_log_names_unique_for_similar_names(tmp_path):
    a = run_check(Check("a b", "echo one; false"), tmp_path, tmp_path)
    b = run_check(Check("a_b", "echo two; false"), tmp_path, tmp_path)
    assert a.log != b.log
    assert a.log.read_text() == "one\n"
    assert b.log.read_text() == "two\n"


def test_missing_cwd_fails_cleanly(tmp_path, monkeypatch, capsys):
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    code = run_checks.main(
        ["--title", "Lint", "--checks", "a: true\nb: true", "--cwd", str(tmp_path / "nope")]
    )
    out = capsys.readouterr().out
    assert code == 1
    assert out.count("::group::") == out.count("::endgroup::") == 2
    assert "| a | ❌ failed |" in out and "| b | ❌ failed |" in out
    assert "could not start the check" in out
