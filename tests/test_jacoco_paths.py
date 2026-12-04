import runpy
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

import jacoco_paths
import pytest
from jacoco_paths import gradle_root, index_sources, is_jacoco, main, module_dir, rewrite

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


@pytest.fixture(autouse=True)
def fresh_cache():
    jacoco_paths._INDEX_CACHE.clear()
    yield
    jacoco_paths._INDEX_CACHE.clear()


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
    jacoco_paths._INDEX_CACHE.clear()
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


KOTLIN = """<report name="app">
  <package name="org/acme/text">
    <class name="org/acme/text/TextKt" sourcefilename="Text.kt"/>
    <sourcefile name="Text.kt"/>
  </package>
</report>
"""


def test_kotlin_without_the_root_package_directory_matches_by_file_name(tmp_path):
    touch(tmp_path / "app/src/main/kotlin/text/Text.kt")
    touch(tmp_path / "app/docs/Text.kt")
    report = tmp_path / "app/build/reports/kover/report.xml"
    report.parent.mkdir(parents=True)
    report.write_text(KOTLIN)
    assert rewrite(report, report, tmp_path) == 2
    assert names(report)[1] == ["app/src/main/kotlin/text/Text.kt"]


def test_aggregated_report_resolves_across_the_gradle_root(tmp_path):
    root = tmp_path / "proj"
    touch(root / "settings.gradle.kts")
    touch(root / "app/build.gradle.kts")
    touch(root / "app/src/main/kotlin/example/Text.kt")
    touch(root / "app/build/tmp/example/Text.kt")
    report = root / "coverage/build/reports/jacoco/testCodeCoverageReport/report.xml"
    report.parent.mkdir(parents=True)
    report.write_text(REPORT)
    assert rewrite(report, report, tmp_path) == 2
    assert names(report)[1][0] == "proj/app/src/main/kotlin/example/Text.kt"


def test_own_module_wins_over_other_modules(tmp_path):
    touch(tmp_path / "settings.gradle")
    for module in ("a", "b"):
        touch(tmp_path / module / "build.gradle")
        touch(tmp_path / module / "src/main/kotlin/example/Text.kt")
    report = tmp_path / "b/build/reports/jacoco/test/r.xml"
    report.parent.mkdir(parents=True)
    report.write_text(REPORT)
    assert rewrite(report, report, tmp_path) == 2
    assert names(report)[1][0] == "b/src/main/kotlin/example/Text.kt"


def test_unresolved_files_are_warned_about_once(project, capsys):
    workspace, report = project
    rewrite(report, report, workspace)
    out = capsys.readouterr().out
    assert out.count("::warning::") == 1
    assert "source file example/Gone.kt not found or ambiguous" in out


def test_ambiguous_default_package_warning_names_the_file(project, capsys):
    workspace, report = project
    module = report.parents[4]
    (module / "src/main/java/Main.java").unlink()
    touch(module / "src/a/java/Main.java")
    touch(module / "src/b/java/Main.java")
    rewrite(report, report, workspace)
    assert "source file Main.java not found or ambiguous; it stays Main.java" in capsys.readouterr().out


def test_only_gradle_build_output_is_pruned(tmp_path):
    touch(tmp_path / "build.gradle.kts")
    touch(tmp_path / "src/main/kotlin/build/Tool.kt")
    touch(tmp_path / "lib/build.gradle")
    touch(tmp_path / "lib/build/Generated.kt")
    touch(tmp_path / "build/Out.kt")
    touch(tmp_path / "docs/build/Page.kt")
    index = index_sources(str(tmp_path), str(tmp_path / "other"))
    assert sorted(index) == ["Page.kt", "Tool.kt", "build.gradle", "build.gradle.kts"]


def test_module_build_dir_is_pruned_without_gradle_files(tmp_path):
    touch(tmp_path / "m/build/Out.kt")
    touch(tmp_path / "m/src/In.kt")
    assert sorted(index_sources(str(tmp_path), str(tmp_path / "m"))) == ["In.kt"]


def test_index_is_cached_per_root(tmp_path):
    touch(tmp_path / "A.kt")
    first = index_sources(str(tmp_path), str(tmp_path))
    touch(tmp_path / "B.kt")
    assert index_sources(str(tmp_path), str(tmp_path)) is first


def test_gradle_root(tmp_path):
    touch(tmp_path / "proj/settings.gradle")
    module = str(tmp_path / "proj/app")
    assert gradle_root(module, str(tmp_path)) == str(tmp_path / "proj")
    assert gradle_root(str(tmp_path / "plain/app"), str(tmp_path)) == str(tmp_path / "plain/app")
    assert gradle_root(module, str(tmp_path / "proj/app")) == module
    assert gradle_root(module, str(tmp_path / "elsewhere")) == module


def test_is_jacoco_reads_only_the_root(tmp_path):
    report = tmp_path / "r.xml"
    report.write_text('<report name="x"><broken')
    assert is_jacoco(report)
    binary = tmp_path / "b.xml"
    binary.write_bytes(b'<?xml version="1.0" encoding="utf-8"?><a>\xff\xfe</a>')
    assert not is_jacoco(binary)


def kotlin_report(tmp_path: Path, module: str, package: str = "org/acme/text", name: str = "Text.kt") -> Path:
    report = tmp_path / module / "build/reports/kover/report.xml"
    report.parent.mkdir(parents=True, exist_ok=True)
    report.write_text(
        f'<report name="r"><package name="{package}"><sourcefile name="{name}"/></package></report>'
    )
    return report


@pytest.mark.parametrize(
    "directory", ["src/main/kotlin/text", "src/main/kotlin/acme/text", "src/main/kotlin"]
)
def test_file_name_fallback_accepts_omitted_root_packages(tmp_path, directory):
    touch(tmp_path / "app" / directory / "Text.kt")
    report = kotlin_report(tmp_path, "app")
    assert rewrite(report, report, tmp_path) == 1
    assert names(report)[1] == [f"app/{directory}/Text.kt"]


def test_file_name_fallback_rejects_other_packages(tmp_path, capsys):
    # The real Mapper is generated under build/; a same-named file in another package is not it.
    touch(tmp_path / "settings.gradle.kts")
    touch(tmp_path / "a/build.gradle.kts")
    touch(tmp_path / "a/build/generated/ksp/main/kotlin/org/acme/data/Mapper.kt")
    touch(tmp_path / "b/src/main/kotlin/org/acme/ui/Mapper.kt")
    report = kotlin_report(tmp_path, "a", "org/acme/data", "Mapper.kt")
    assert rewrite(report, report, tmp_path) == 0
    assert names(report)[1] == ["Mapper.kt"]
    assert "source file org/acme/data/Mapper.kt not found or ambiguous" in capsys.readouterr().out
    touch(tmp_path / "b/src/main/kotlin/acme/Mapper.kt")
    jacoco_paths._INDEX_CACHE.clear()
    assert rewrite(report, report, tmp_path) == 0


def test_default_package_needs_the_source_root(tmp_path):
    touch(tmp_path / "app/src/main/java/other/Main.java")
    report = kotlin_report(tmp_path, "app", "", "Main.java")
    assert rewrite(report, report, tmp_path) == 0
    touch(tmp_path / "app/src/main/java/Main.java")
    jacoco_paths._INDEX_CACHE.clear()
    assert rewrite(report, report, tmp_path) == 1
    assert names(report)[1] == ["app/src/main/java/Main.java"]


def test_exact_match_elsewhere_and_fallback_in_own_module_is_ambiguous(tmp_path, capsys):
    touch(tmp_path / "settings.gradle")
    touch(tmp_path / "a/src/main/kotlin/org/acme/text/Text.kt")
    touch(tmp_path / "b/src/main/kotlin/text/Text.kt")
    report = kotlin_report(tmp_path, "b")
    assert rewrite(report, report, tmp_path) == 0
    assert "org/acme/text/Text.kt not found or ambiguous" in capsys.readouterr().out
    (tmp_path / "b/src/main/kotlin/text/Text.kt").unlink()
    jacoco_paths._INDEX_CACHE.clear()
    assert rewrite(report, report, tmp_path) == 1
    assert names(report)[1] == ["a/src/main/kotlin/org/acme/text/Text.kt"]


def test_exact_match_in_own_module_beats_fallbacks(tmp_path):
    touch(tmp_path / "settings.gradle")
    touch(tmp_path / "b/src/main/kotlin/org/acme/text/Text.kt")
    touch(tmp_path / "b/src/main/kotlin/text/Text.kt")
    report = kotlin_report(tmp_path, "b")
    assert rewrite(report, report, tmp_path) == 1
    assert names(report)[1] == ["b/src/main/kotlin/org/acme/text/Text.kt"]
