import json
import runpy
import sys
import zipfile

import ha_package
import pytest
from ha_package import build_zip, find_component, stamp_manifest, zip_name


def make_repo(tmp_path, domain="guest_wifi", hacs=None):
    comp = tmp_path / "custom_components" / domain
    (comp / "__pycache__").mkdir(parents=True)
    (comp / "__pycache__" / "x.cpython-312.pyc").write_bytes(b"junk")
    (comp / "stray.pyc").write_bytes(b"junk")
    (comp / "translations").mkdir()
    (comp / "translations" / "en.json").write_text("{}\n")
    (comp / "__init__.py").write_text("# init\n")
    (comp / "manifest.json").write_text(
        json.dumps({"domain": domain, "name": "Guest", "version": "0.0.0", "codeowners": []})
    )
    if hacs is not None:
        (tmp_path / "hacs.json").write_text(json.dumps(hacs))
    return comp


def test_find_component_requires_exactly_one(tmp_path):
    with pytest.raises(SystemExit):
        find_component(tmp_path)
    comp = make_repo(tmp_path)
    assert find_component(tmp_path) == comp
    (tmp_path / "custom_components" / "other").mkdir()
    with pytest.raises(SystemExit, match="other"):
        find_component(tmp_path)


def test_stamp_keeps_key_order():
    out = stamp_manifest('{"domain": "a", "version": "0", "name": "n"}', "1.2.3")
    assert out == '{\n  "domain": "a",\n  "version": "1.2.3",\n  "name": "n"\n}\n'
    assert list(json.loads(stamp_manifest('{"domain": "a"}', "1")))[-1] == "version"


def test_zip_uses_hacs_filename(tmp_path):
    comp = make_repo(tmp_path, hacs={"name": "x", "zip_release": True, "filename": "gw.zip"})
    assert zip_name(tmp_path, comp) == "gw.zip"


def test_zip_name_defaults_to_component(tmp_path):
    comp = make_repo(tmp_path)
    assert zip_name(tmp_path, comp) == "guest_wifi.zip"


def test_zip_layout_and_stamp(tmp_path):
    comp = make_repo(tmp_path)
    out = tmp_path / "out"
    out.mkdir()
    path = build_zip(comp, "2.0.1", out)
    assert path.parent == out
    with zipfile.ZipFile(path) as z:
        names = z.namelist()
        assert names == sorted(names)
        assert "manifest.json" in names and "translations/en.json" in names
        assert not any("__pycache__" in n or n.endswith(".pyc") for n in names)
        assert json.loads(z.read("manifest.json"))["version"] == "2.0.1"


def test_zip_is_reproducible(tmp_path):
    comp = make_repo(tmp_path)
    a = tmp_path / "a"
    b = tmp_path / "b"
    a.mkdir()
    b.mkdir()
    pa = build_zip(comp, "1.0.0", a)
    (comp / "__init__.py").touch()
    pb = build_zip(comp, "1.0.0", b)
    assert pa.read_bytes() == pb.read_bytes()


def test_component_without_manifest_fails_clearly(tmp_path):
    comp = make_repo(tmp_path)
    (comp / "manifest.json").unlink()
    with pytest.raises(SystemExit, match=r"manifest\.json"):
        find_component(tmp_path)


def test_hacs_without_filename_uses_component_name(tmp_path):
    comp = make_repo(tmp_path, hacs={"name": "x"})
    assert zip_name(tmp_path, comp) == "guest_wifi.zip"
    (tmp_path / "hacs.json").write_text(json.dumps({"filename": None}))
    assert zip_name(tmp_path, comp) == "guest_wifi.zip"


@pytest.mark.parametrize(
    "bad",
    ["../x.zip", "a/b.zip", "/abs.zip", "a\\b.zip", "x.tar", "x", "", ".zip.", "..", 5, ["x.zip"], True],
)
def test_hacs_filename_must_be_a_plain_zip_basename(tmp_path, bad):
    comp = make_repo(tmp_path, hacs={"filename": bad})
    with pytest.raises(SystemExit, match="filename"):
        zip_name(tmp_path, comp)


@pytest.mark.parametrize("text", ["{not json", "[]", '"x"', "null"])
def test_malformed_hacs_json_fails_clearly(tmp_path, text):
    comp = make_repo(tmp_path)
    (tmp_path / "hacs.json").write_text(text)
    with pytest.raises(SystemExit, match=r"hacs\.json"):
        zip_name(tmp_path, comp)


def test_unreadable_hacs_json_fails_clearly(tmp_path):
    comp = make_repo(tmp_path)
    (tmp_path / "hacs.json").write_bytes(b"\xff\xfe\x00bad")
    with pytest.raises(SystemExit, match=r"hacs\.json"):
        zip_name(tmp_path, comp)


def test_cli_prints_out_dir_slash_hacs_filename(tmp_path, capsys):
    make_repo(tmp_path, hacs={"filename": "gw.zip"})
    out = tmp_path / "dist" / "nested"
    ha_package.main(["--version", "1.2.3", "--root", str(tmp_path), "--out", str(out)])
    printed = capsys.readouterr().out.strip()
    assert printed == str(out / "gw.zip")
    with zipfile.ZipFile(printed) as z:
        assert json.loads(z.read("manifest.json"))["version"] == "1.2.3"


def test_cli_defaults_to_component_zip_name(tmp_path, capsys):
    make_repo(tmp_path)
    ha_package.main(["--version", "1.0.0", "--root", str(tmp_path), "--out", str(tmp_path / "o")])
    assert capsys.readouterr().out.strip() == str(tmp_path / "o" / "guest_wifi.zip")


def test_script_entry_point(tmp_path, monkeypatch, capsys):
    make_repo(tmp_path)
    argv = ["ha_package.py", "--version", "1.0.0", "--root", str(tmp_path), "--out", str(tmp_path / "o")]
    monkeypatch.setattr(sys, "argv", argv)
    runpy.run_path(ha_package.__file__, run_name="__main__")
    assert capsys.readouterr().out.strip().endswith("guest_wifi.zip")
