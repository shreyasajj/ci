import runpy
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest
from jacoco_paths import main, module_dir, rewrite

REPORT = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<!DOCTYPE report PUBLIC "-//JACOCO//DTD Report 1.1//EN" "report.dtd">
<report name="example">
  <package name="example">
    <class name="example/TextKt" sourcefilename="Text.kt"><counter type="LINE" missed="0" covered="2"/></class>
    <class name="example/Gone" sourcefilename="Gone.kt"/>
    <class name="example/Old"/>
    <sourcefile name="Text.kt"><line nr="5" mi="0" ci="38"/></sourcefile>
    <sourcefile name="Gone.kt"/>
  </package>
  <package name="">
    <class name="Main" sourcefilename="Main.java"/>
    <sourcefile name="Main.java"/>
  </package>
</report>
"""


def touch(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("")
    return path


@pytest.fixture
def project(tmp_path):
    module = tmp_path / "examples" / "gradle"
    touch(module / "src/main/kotlin/example/Text.kt")
    touch(module / "src/main/java/Main.java")
    touch(module / "build/generated/example/Gone.kt")
    touch(module / ".gradle/example/Gone.kt")
    report = module / "build/reports/jacoco/test/jacocoTestReport.xml"
    report.parent.mkdir(parents=True)
    report.write_text(REPORT)
    return tmp_path, report


def names(path: Path) -> tuple[list[str | None], list[str]]:
    root = ET.parse(path).getroot()
    return (
        [c.get("sourcefilename") for c in root.iter("class")],
        [s.get("name") for s in root.iter("sourcefile")],
    )


def test_module_dir_is_the_directory_holding_build(tmp_path):
    assert module_dir(tmp_path / "a/build/reports/jacoco/test/r.xml") == tmp_path / "a"
    assert module_dir(tmp_path / "build/reports/kover/report.xml") == tmp_path
    assert module_dir(tmp_path / "cov/r.xml") == tmp_path / "cov"


def test_rewrite_points_files_at_workspace_relative_paths(project):
    workspace, report = project
    target = workspace / "copy.xml"
    assert rewrite(report, target, workspace) == 4
    classes, files = names(target)
    assert classes == [
        "examples/gradle/src/main/kotlin/example/Text.kt",
        "Gone.kt",
        None,
        "examples/gradle/src/main/java/Main.java",
    ]
    assert files == [
        "examples/gradle/src/main/kotlin/example/Text.kt",
        "Gone.kt",
        "examples/gradle/src/main/java/Main.java",
    ]
    assert ET.parse(target).getroot().find("package/sourcefile/line").get("ci") == "38"
    assert names(report)[0][0] == "Text.kt"


def test_rewrite_outside_the_workspace_uses_absolute_paths(project, tmp_path_factory):
    _, report = project
    other = tmp_path_factory.mktemp("elsewhere")
    assert rewrite(report, report, other) == 4
    path = names(report)[1][0]
    assert Path(path).is_absolute()
    assert path.endswith("/src/main/kotlin/example/Text.kt")


def test_rewrite_prefers_main_when_ambiguous(project):
    workspace, report = project
    module = report.parents[4]
    touch(module / "src/test/kotlin/example/Text.kt")
    assert rewrite(report, report, workspace) == 4
    assert names(report)[1][0] == "examples/gradle/src/main/kotlin/example/Text.kt"


def test_rewrite_leaves_unresolvable_ambiguity(project):
    workspace, report = project
    module = report.parents[4]
    touch(module / "src/debug/java/Main.java")
    touch(module / "src/release/java/Main.java")
    touch(module / "src/test/java/Main.java")
    assert rewrite(report, report, workspace) == 4
    assert names(report)[1][2] == "examples/gradle/src/main/java/Main.java"
    (module / "src/main/java/Main.java").unlink()
    report.write_text(REPORT)
    assert rewrite(report, report, workspace) == 2
    assert names(report)[1][2] == "Main.java"


def test_rewrite_ignores_other_files(tmp_path):
    cobertura = tmp_path / "coverage.xml"
    cobertura.write_text('<coverage line-rate="1"/>')
    broken = tmp_path / "broken.xml"
    broken.write_text("<report")
    lcov = tmp_path / "lcov.info"
    lcov.write_text("SF:x\n")
    for path in (cobertura, broken, lcov):
        before = path.read_text()
        assert rewrite(path, path, tmp_path) == 0
        assert path.read_text() == before
    nameless = tmp_path / "nameless.xml"
    nameless.write_text("<report/>")
    assert rewrite(nameless, nameless, tmp_path) == 0


def test_main_rewrites_in_place_by_default(project, monkeypatch, capsys):
    workspace, report = project
    monkeypatch.setenv("GITHUB_WORKSPACE", str(workspace))
    assert main([str(report)]) == 0
    assert names(report)[1][0] == "examples/gradle/src/main/kotlin/example/Text.kt"
    assert "4 source paths" in capsys.readouterr().out


def test_main_with_output_and_workspace(project, tmp_path, monkeypatch):
    workspace, report = project
    monkeypatch.delenv("GITHUB_WORKSPACE", raising=False)
    target = tmp_path / "out.xml"
    assert main([str(report), "--output", str(target), "--workspace", str(workspace)]) == 0
    assert names(target)[1][0] == "examples/gradle/src/main/kotlin/example/Text.kt"


def test_main_defaults_to_the_current_directory(project, monkeypatch):
    workspace, report = project
    monkeypatch.delenv("GITHUB_WORKSPACE", raising=False)
    monkeypatch.chdir(workspace)
    assert main([str(report)]) == 0
    assert names(report)[1][0] == "examples/gradle/src/main/kotlin/example/Text.kt"


def test_runs_as_a_script(project, monkeypatch):
    workspace, report = project
    monkeypatch.setenv("GITHUB_WORKSPACE", str(workspace))
    monkeypatch.setattr(sys, "argv", ["jacoco_paths.py", str(report)])
    script = Path(__file__).parents[1] / "scripts" / "jacoco_paths.py"
    with pytest.raises(SystemExit) as exc:
        runpy.run_path(str(script), run_name="__main__")
    assert exc.value.code == 0
