import gzip
import io
import runpy
import struct
import sys
import tarfile
import zipfile

import elf_floor
import pytest
from elf_files import ElfSpec, make_elf
from elf_floor import ElfError, classify, main, newer, parse_elf, parse_version

PRIVATE = "Qt_6_PRIVATE_API"
APP = [("libc.so.6", ["GLIBC_2.4", "GLIBC_2.38"]), ("libstdc++.so.6", ["GLIBCXX_3.4.32", "CXXABI_1.3.9"])]


@pytest.fixture(autouse=True)
def no_summary(monkeypatch):
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)


def elf(*versions, **spec):
    return make_elf(ElfSpec(versions=list(versions), **spec))


def libc(*names, **spec):
    return elf(("libc.so.6", list(names)), **spec)


def check(tmp_path, capsys, data, *options, name="app"):
    (tmp_path / name).write_bytes(data)
    code = main(["--paths", str(tmp_path / name), *options])
    return code, capsys.readouterr().out


def errors(out):
    return [line for line in out.splitlines() if line.startswith("::error")]


def tar_bytes(files, mode="w:gz"):
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode=mode) as archive:
        for name, data in files.items():
            info = tarfile.TarInfo(name)
            if data is None:
                info.type, info.linkname = tarfile.SYMTYPE, "/elsewhere"
                archive.addfile(info)
            else:
                info.size = len(data)
                archive.addfile(info, io.BytesIO(data))
    return buffer.getvalue()


def zip_bytes(files, prefix=b""):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.mkdir("folder")
        for name, data in files.items():
            archive.writestr(name, data)
    return prefix + buffer.getvalue()


@pytest.mark.parametrize("sections", [True, False])
@pytest.mark.parametrize(("order", "machine"), [("<", 62), (">", 22), ("<", 999)])
@pytest.mark.parametrize("bits", [32, 64])
def test_reads_every_size_and_byte_order(bits, order, machine, sections):
    data = elf(*APP, bits=bits, order=order, machine=machine, sections=sections)
    found = parse_elf("app", data)
    assert found.bits == bits
    assert found.machine == {62: "x86-64", 22: "s390x", 999: "machine 999"}[machine]
    assert found.needed == ["libc.so.6", "libstdc++.so.6"]
    assert found.versions == [
        ("libc.so.6", "GLIBC_2.4"),
        ("libc.so.6", "GLIBC_2.38"),
        ("libstdc++.so.6", "GLIBCXX_3.4.32"),
        ("libstdc++.so.6", "CXXABI_1.3.9"),
    ]
    assert found.private_symbols == {}


def test_files_without_needs():
    assert parse_elf("static", elf(dynamic=False)).needed == []
    assert parse_elf("plugin", elf(needed=[])).versions == []
    only_needed = parse_elf("old", elf(needed=["libfoo.so.1"]))
    assert only_needed.needed == ["libfoo.so.1"] and only_needed.versions == []


def test_dynamic_segment_without_an_end_tag():
    assert parse_elf("app", libc("GLIBC_2.4", end_tag=False)).versions == [("libc.so.6", "GLIBC_2.4")]


def test_separate_debug_information_is_not_read():
    assert parse_elf("app.debug", libc("GLIBC_2.99", debug_only=True)).versions == []


@pytest.mark.parametrize(
    ("data", "message"),
    [
        (b"\x7fELF", "truncated or damaged"),
        (libc("GLIBC_2.4")[:40], "truncated or damaged"),
        (libc("GLIBC_2.4", sections=False)[:-60], "truncated or damaged"),
        (b"\x7fELF\x07\x01" + bytes(60), "unknown ELF class"),
        (b"\x7fELF\x02\x03" + bytes(60), "unknown ELF class"),
        (libc("GLIBC_2.4", drop_tags=(5,)), "no dynamic string table"),
        (libc("GLIBC_2.4", tags={5: 1}), "in no loaded segment"),
        (libc("GLIBC_2.4", tags={10: 3}), "outside the string table"),
        (libc("GLIBC_2.4", tags={1: 9999}), "outside the string table"),
    ],
)
def test_damaged_files_are_errors(data, message, tmp_path, capsys):
    with pytest.raises(ElfError, match=message):
        parse_elf("bad", data)
    code, out = check(tmp_path, capsys, data, "--glibc", "2.39")
    assert code == 1
    assert message in errors(out)[0]


def test_versions_compare_numerically():
    assert newer(parse_version("2.39"), parse_version("2.4"))
    assert not newer(parse_version("2.4"), parse_version("2.39"))
    assert not newer(parse_version("2.39.0"), parse_version("2.39"))
    assert newer(parse_version("2.39.1"), parse_version("2.39"))


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("GLIBC_2.39", ("GLIBC", (2, 39), False)),
        ("GLIBCXX_3.4.33", ("GLIBCXX", (3, 4, 33), False)),
        ("GLIBCXX_IEEE128_3.4.29", ("GLIBCXX", (3, 4, 29), False)),
        ("CXXABI_LDBL_1.3", ("CXXABI", (1, 3), False)),
        ("CXXABI_FLOAT128", ("CXXABI", (1, 3, 9), False)),
        ("GLIBC_ABI_DT_RELR", ("GLIBC", (2, 36), False)),
        ("GLIBC_PRIVATE", ("GLIBC", None, False)),
        ("Qt_6", ("Qt", (6,), False)),
        ("Qt_6.8", ("Qt", (6, 8), False)),
        ("Qt_6_PRIVATE_API", ("Qt", (6,), True)),
        ("Qt_6.10_PRIVATE_API", ("Qt", (6, 10), True)),
        ("GCC_3.0", None),
        ("LIBSYSTEMD_209", None),
    ],
)
def test_classify(name, expected):
    assert classify(name) == expected


def test_passes_at_the_floor_and_lists_the_maxima(tmp_path, capsys):
    data = elf(*APP, ("libQt6Core.so.6", ["Qt_6", "Qt_6.8"]))
    code, out = check(tmp_path, capsys, data, "--glibc", "2.38", "--glibcxx", "3.4.32", "--qt", "6.8")
    assert code == 0 and errors(out) == []
    assert "| **Newest allowed** | | 2.38 | 3.4.32 | 1.3.14 | 6.8 | |" in out
    assert "app | x86-64, 64-bit | 2.38 | 3.4.32 | 1.3.9 | 6.8 | ✅ passed |" in out


@pytest.mark.parametrize(
    ("library", "version", "options"),
    [
        ("libm.so.6", "GLIBC_2.40", ["--glibc", "2.39"]),
        ("ld-linux.so.2", "GLIBC_PRIVATE", ["--glibc", "2.39"]),
        ("libstdc++.so.6", "GLIBCXX_3.4.34", ["--glibcxx", "3.4.33"]),
        ("libstdc++.so.6", "CXXABI_1.3.16", ["--glibcxx", "3.4.33"]),
        ("libQt6Core.so.6", "Qt_6.10", ["--qt", "6.8"]),
        ("libQt7Core.so.7", "Qt_7", ["--qt", "6.8"]),
        ("libQt6Core.so.6", "Qt_6.10_PRIVATE_API", ["--qt", "6.8"]),
        ("libQt6Core.so.6", PRIVATE, ["--forbid-qt-private", "true"]),
    ],
)
def test_above_the_floor_names_the_version_and_library(tmp_path, capsys, library, version, options):
    data = elf((library, [version]), ("libc.so.6", ["GLIBC_2.4"]))
    code, out = check(tmp_path, capsys, data, *options)
    assert code == 1
    (error,) = errors(out)
    assert error.startswith("::error title=ELF floor::") and f"{version} from {library}" in error
    assert "❌" in out


def test_unchecked_families_pass(tmp_path, capsys):
    data = elf(
        ("libstdc++.so.6", ["GLIBCXX_3.4.99", "CXXABI_1.3.99"]), ("libQt6Qml.so.6", [PRIVATE, "GCC_3.0"])
    )
    code, out = check(tmp_path, capsys, data, "--glibc", "2.39")
    assert code == 0
    assert "| 3.4.99 | 1.3.99 | 6 (private) | ✅ passed |" in out
    # No CXXABI version is known for a libstdc++ older than the table.
    assert check(tmp_path, capsys, elf(("l", ["CXXABI_1.3.99"])), "--glibcxx", "3.4.9")[0] == 0


@pytest.mark.parametrize("bits", [32, 64])
def test_allowed_private_symbols(tmp_path, capsys, bits):
    data = elf(
        ("libQt6Qml.so.6", ["Qt_6", PRIVATE]),
        symbols=[("local", ""), ("_Zpublic", "Qt_6"), ("_Zone", PRIVATE), ("_Ztwo", PRIVATE)],
        bits=bits,
    )
    forbid = ("--forbid-qt-private", "true", "--allow-qt-private")
    code, out = check(tmp_path, capsys, data, *forbid, "_Zone\n_Ztwo\n")
    assert code == 0 and "6 (private)" in out
    code, out = check(tmp_path, capsys, data, *forbid, "_Zone")
    assert code == 1
    assert errors(out)[0].endswith(f"{PRIVATE} from libQt6Qml.so.6 is Qt's private ABI: _Ztwo")


def test_private_symbols_are_named_with_their_library(tmp_path, capsys):
    many = [f"_Z{n}" for n in range(60)]
    data = elf(("libQt6Qml.so.6", [PRIVATE]), symbols=[(name, PRIVATE) for name in many])
    _, out = check(tmp_path, capsys, data, "--forbid-qt-private", "true")
    assert "_Z49 and 10 more" in errors(out)[0] and "_Z50" not in errors(out)[0]
    # Each library has a version entry, so a number, of its own.
    data = elf(
        ("libQt6Gui.so.6", [PRIVATE]),
        ("libQt6Qml.so.6", ["Qt_6.10_PRIVATE_API"]),
        symbols=[("_Zgui", PRIVATE), ("_Zqml", "Qt_6.10_PRIVATE_API")],
    )
    _, out = check(tmp_path, capsys, data, "--forbid-qt-private", "true", "--allow-qt-private", "_Zgui")
    assert errors(out)[0].endswith("app: Qt_6.10_PRIVATE_API from libQt6Qml.so.6 is Qt's private ABI: _Zqml")


@pytest.mark.parametrize(
    ("spec", "message"),
    [
        ({"sections": False}, "without section headers its symbols are unknown"),
        ({"drop_tags": (0x6FFFFFF0,)}, "its symbols are unknown"),
        ({"symbols": []}, "is Qt's private ABI"),
    ],
)
def test_private_abi_without_known_symbols_is_not_allowed(tmp_path, capsys, spec, message):
    data = elf(("libQt6Qml.so.6", [PRIVATE]), **{"symbols": [("_Zone", PRIVATE)], **spec})
    code, out = check(tmp_path, capsys, data, "--forbid-qt-private", "true", "--allow-qt-private", "_Zone")
    assert code == 1 and message in errors(out)[0]


def test_allow_needed(tmp_path, capsys):
    data = elf(needed=["libc.so.6", "libQt6Core.so.6", "libQt6Quick.so.6"])
    allowed = "libc.so.6\n# Qt\nlibQt6[CG]*.so.6"
    code, out = check(tmp_path, capsys, data, "--allow-needed", allowed)
    assert code == 1
    assert errors(out)[0].endswith("app: needs libQt6Quick.so.6, which is not in allow-needed")
    assert check(tmp_path, capsys, data, "--allow-needed", "libc.so.6\nlibQt6*")[0] == 0


OLD, NEW = libc("GLIBC_2.4"), libc("GLIBC_2.41")


@pytest.mark.parametrize(
    ("name", "data"),
    [
        ("a.tar.gz", tar_bytes({"bin/new": NEW, "bin/old": OLD, "link": None, "README": b"x"})),
        ("a.tar.xz", tar_bytes({"bin/new": NEW, "bin/old": OLD}, "w:xz")),
        ("a.tar", tar_bytes({"bin/new": NEW, "bin/old": OLD}, "w:")),
        ("a.zip", zip_bytes({"bin/new": NEW, "bin/old": OLD})),
        ("a.pyz", zip_bytes({"bin/new": NEW, "bin/old": OLD}, b"#!/usr/bin/env python3\n")),
        ("no-suffix", tar_bytes({"bin/new": NEW, "bin/old": OLD})),
    ],
)
def test_archives(tmp_path, capsys, name, data):
    code, out = check(tmp_path, capsys, data, "--glibc", "2.39", name=name)
    assert code == 1
    (error,) = errors(out)
    assert f"{name}!bin/new: GLIBC_2.41 from libc.so.6 is above 2.39" in error
    assert f"{name}!bin/old | x86-64, 64-bit | 2.4 |" in out


def test_directory_with_nested_archives(tmp_path, capsys):
    root = tmp_path / "dist"
    (root / "sub").mkdir(parents=True)
    (root / "sub" / "app.zip").write_bytes(zip_bytes({"inner.tar.gz": tar_bytes({"lib.so": NEW})}))
    (root / "app.1.gz").write_bytes(gzip.compress(b"a manual page"))
    (root / "link").symlink_to(root / "sub" / "app.zip")
    assert main(["--paths", str(root), "--glibc", "2.39"]) == 1
    (error,) = errors(capsys.readouterr().out)
    assert "sub/app.zip!inner.tar.gz!lib.so: GLIBC_2.41" in error


def test_what_cannot_be_searched_fails(tmp_path, capsys):
    whole = tar_bytes({"app": OLD * 50})
    deep = tar_bytes({"app": OLD})
    for _ in range(4):
        deep = tar_bytes({"next.tar.gz": deep})
    for name, data, message in (
        ("cut.tar.gz", whole[:-40], "cannot read the archive"),
        ("text.pyz", b"print()", "cannot read the archive"),
        ("app.deb", b"!<arch>\n", "cannot look inside"),
        ("deep.tar.gz", deep, "nested too deep"),
    ):
        code, out = check(tmp_path, capsys, data, "--glibc", "2.39", name=name)
        assert code == 1
        assert message in errors(out)[0]


def test_an_entry_without_elf_files_fails(tmp_path, capsys):
    (tmp_path / "old").write_bytes(OLD)
    (tmp_path / "empty").mkdir()
    (tmp_path / "notes").write_text("text")
    for missing in ("empty", "notes", "gone", "gone-*"):
        paths = f"{tmp_path / 'old'}\n{tmp_path / missing}"
        assert main(["--paths", paths, "--glibc", "2.39"]) == 1
        (error,) = errors(capsys.readouterr().out)
        assert f"{missing}: no ELF file found there" in error


def test_glob(tmp_path, capsys):
    (tmp_path / "a.so").write_bytes(OLD)
    (tmp_path / "b.so").write_bytes(OLD)
    assert main(["--paths", str(tmp_path / "*.so"), "--glibc", "2.39"]) == 0
    assert capsys.readouterr().out.count("✅ passed") == 2


@pytest.mark.parametrize(
    ("options", "message"),
    [
        (["--paths", "x"], "nothing to check"),
        (["--paths", " \n#x", "--glibc", "2.39"], "paths is empty"),
        (["--paths", "x", "--glibc", "GLIBC_2.39"], "glibc: not a dotted version"),
        (["--paths", "x", "--forbid-qt-private", "yes"], "must be true or false"),
        (["--paths", "x", "--qt", "6.8", "--allow-qt-private", "a"], "needs forbid-qt-private"),
    ],
)
def test_bad_inputs(capsys, options, message):
    assert main(options) == 2
    assert message in errors(capsys.readouterr().out)[0]


def test_summary_file(tmp_path, monkeypatch, capsys):
    summary = tmp_path / "summary.md"
    summary.write_text("earlier\n")
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    assert check(tmp_path, capsys, OLD, "--glibc", "2.39", "--title", "Floor")[0] == 0
    assert summary.read_text().startswith("earlier\n## Floor\n")


def test_script_entry_point(tmp_path, monkeypatch):
    (tmp_path / "app").write_bytes(NEW)
    monkeypatch.setattr(sys, "argv", ["elf_floor.py", "--paths", str(tmp_path / "app"), "--glibc", "2.39"])
    with pytest.raises(SystemExit) as info:
        runpy.run_path(elf_floor.__file__, run_name="__main__")
    assert info.value.code == 1


def test_struct_sizes_of_the_fixture():
    # The fixture and the parser must not share a mistake about the header sizes.
    assert struct.calcsize("<HHIQQQIHHHHHH") + 16 == 64 and struct.calcsize("<HHIIIIIHHHHHH") + 16 == 52
