import runpy
import sys
from pathlib import Path

import pytest
from release_layout import INCOMPLETE, LAYOUT, MARKER, MARKER_FILE, files, has_marker, main, tidy


def write(path: Path, text: str = "x") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def test_marker_folder_is_removed_and_artifacts_kept(tmp_path):
    write(tmp_path / MARKER / MARKER_FILE)
    write(tmp_path / "release-ha-zip" / "x.zip")
    assert tidy(tmp_path) == []
    assert sorted(p.name for p in tmp_path.iterdir()) == ["release-ha-zip"]
    assert files(tmp_path) == [str(tmp_path / "release-ha-zip" / "x.zip")]


def test_lone_marker_means_no_release_artifacts(tmp_path):
    # With no release artifact the marker is the only match and download-artifact extracts it flat.
    write(tmp_path / MARKER_FILE)
    assert tidy(tmp_path) == []
    assert list(tmp_path.iterdir()) == []


def test_missing_directory_is_incomplete(tmp_path):
    assert tidy(tmp_path / "missing") == [INCOMPLETE]
    assert files(tmp_path / "missing") == []


def test_download_without_marker_is_incomplete(tmp_path):
    # The artifact list lagged: download-artifact found only the older artifact, extracted flat.
    write(tmp_path / "x.zip")
    assert not has_marker(tmp_path)
    assert tidy(tmp_path) == [INCOMPLETE]
    assert (tmp_path / "x.zip").is_file()


def test_has_marker(tmp_path, capsys):
    assert main(["--dir", str(tmp_path), "--has-marker"]) == 1
    assert f"::warning::{INCOMPLETE}" in capsys.readouterr().err
    write(tmp_path / MARKER_FILE)
    assert main(["--dir", str(tmp_path), "--has-marker"]) == 0
    (tmp_path / MARKER_FILE).unlink()
    write(tmp_path / MARKER / MARKER_FILE)
    assert main(["--dir", str(tmp_path), "--has-marker"]) == 0
    assert (tmp_path / MARKER).is_dir()


def test_unexpected_entries_fail(tmp_path):
    write(tmp_path / MARKER / MARKER_FILE)
    write(tmp_path / "loose.zip")
    write(tmp_path / "other" / "a.txt")
    write(tmp_path / "release-a" / "sub" / ".hidden")
    assert tidy(tmp_path) == [
        f"unexpected file 'loose.zip' in the downloaded release artifacts: {LAYOUT}",
        f"unexpected folder 'other' in the downloaded release artifacts: {LAYOUT}",
    ]
    assert str(tmp_path / "release-a" / "sub" / ".hidden") in files(tmp_path)


def test_main(tmp_path, capsys):
    write(tmp_path / MARKER / MARKER_FILE)
    write(tmp_path / "release-a" / "a.txt")
    assert main(["--dir", str(tmp_path)]) == 0
    assert capsys.readouterr().out == f"Release files (release/**/*):\n{tmp_path / 'release-a' / 'a.txt'}\n"
    write(tmp_path / MARKER / MARKER_FILE)
    write(tmp_path / "stray.txt")
    assert main(["--dir", str(tmp_path)]) == 1
    assert (
        "::error::unexpected file 'stray.txt' in the downloaded release artifacts" in capsys.readouterr().err
    )


def test_runs_as_script(tmp_path, monkeypatch):
    script = Path(__file__).parent.parent / "scripts" / "release_layout.py"
    write(tmp_path / MARKER_FILE)
    monkeypatch.setattr(sys, "argv", [str(script), "--dir", str(tmp_path)])
    with pytest.raises(SystemExit) as exc:
        runpy.run_path(str(script), run_name="__main__")
    assert exc.value.code == 0
