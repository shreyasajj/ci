import runpy
import sys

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


def test_render_failed_check_with_empty_log_still_gets_details(tmp_path):
    empty = tmp_path / "a.log"
    empty.write_text("")
    blank = tmp_path / "b.log"
    blank.write_text("\n  \n")
    gone = tmp_path / "missing.log"
    results = [
        CheckResult("a", "failure", empty),
        CheckResult("b", "failure", blank),
        CheckResult("c", "failure", gone),
    ]
    out = render("Lint", results)
    assert out.count("<details>") == out.count("</details>") == 3
    for name in "abc":
        assert f"<details><summary>{name} (no output)</summary>" in out
    assert out.count("produced no output") == 3


def test_render_cuts_long_log_with_note(tmp_path):
    log = tmp_path / "a.log"
    log.write_text("".join(f"line {i}\n" for i in range(1, 401)))
    out = render("Lint", [CheckResult("a", "failure", log)])
    assert "(400 lines of output)" in out
    assert "line 300\n" in out and "line 301\n" not in out
    assert "The first 300 lines; the job log has all 400." in out


def test_main_rejects_bad_checks(tmp_path, capsys):
    code = run_checks.main(["--title", "Lint", "--checks", "no colon here", "--cwd", str(tmp_path)])
    captured = capsys.readouterr()
    assert code == 2
    assert captured.err.startswith("::error::check needs a 'name: command' form")
    assert captured.out == ""


def test_main_appends_to_summary_file(tmp_path, monkeypatch):
    summary = tmp_path / "summary.md"
    summary.write_text("earlier\n")
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    code = run_checks.main(["--title", "Lint", "--checks", "ok: true", "--cwd", str(tmp_path)])
    assert code == 0
    text = summary.read_text()
    assert text.startswith("earlier\n## Lint\n")
    assert "| ok | ✅ passed |" in text


def test_script_entry_point_exits_with_main_code(tmp_path, monkeypatch):
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    monkeypatch.setattr(
        sys, "argv", ["run_checks.py", "--title", "T", "--checks", "x: exit 1", "--cwd", str(tmp_path)]
    )
    with pytest.raises(SystemExit) as info:
        runpy.run_path(run_checks.__file__, run_name="__main__")
    assert info.value.code == 1
