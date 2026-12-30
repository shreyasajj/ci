"""Fail when an ELF file needs a newer glibc, libstdc++ or Qt than the oldest target has.

Reads what the dynamic loader reads: the PT_DYNAMIC segment's needed libraries (DT_NEEDED) and
the symbol versions required of them (DT_VERNEED, the .gnu.version_r section), so it needs no
binutils and works on stripped files of any architecture. Directories and archives (tar, zip and
what is built on them, such as .pyz and .whl) are searched, archives inside them too.
"""

import argparse
import fnmatch
import glob
import io
import lzma
import os
import re
import struct
import sys
import tarfile
import zipfile
import zlib
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path

from annotations import escape_data, list_lines
from markdown import cell

ELF_MAGIC = b"\x7fELF"
TAR_MAGICS = (b"\x1f\x8b", b"\xfd7zXZ\0", b"BZh")
TAR_SUFFIXES = (".tar", ".tgz", ".txz", ".tbz2", ".tar.gz", ".tar.xz", ".tar.bz2")
ZIP_SUFFIXES = (".zip", ".pyz", ".whl")
# Containers that hold files this script cannot see into; skipping one silently would pass it.
OPAQUE_SUFFIXES = (".deb", ".rpm", ".7z", ".zst", ".tzst", ".appimage", ".snap", ".flatpak")
MAX_DEPTH = 4
MAX_SYMBOLS = 50  # named in one message
MACHINES = {3: "x86", 20: "ppc", 21: "ppc64", 22: "s390x", 40: "arm", 62: "x86-64", 183: "aarch64"}
MACHINES |= {243: "riscv", 258: "loongarch"}

ARCHIVE_ERRORS = (tarfile.TarError, zipfile.BadZipFile, zlib.error, lzma.LZMAError, EOFError, OSError)
ARCHIVE_ERRORS += (RuntimeError, ValueError)  # an encrypted zip, an impossible header

PT_LOAD, PT_DYNAMIC = 1, 2
SHT_NOBITS, SHT_DYNSYM = 8, 11
DT_NEEDED, DT_STRTAB, DT_STRSZ = 1, 5, 10
DT_VERSYM, DT_VERNEED, DT_VERNEEDNUM = 0x6FFFFFF0, 0x6FFFFFFE, 0x6FFFFFFF

FAMILIES = ("GLIBC", "GLIBCXX", "CXXABI", "Qt")
VERSION_RE = re.compile(r"(GLIBCXX|GLIBC|CXXABI|Qt)_(?:LDBL_|IEEE128_)?(\d+(?:\.\d+)*)(_PRIVATE_API)?")
# Versions without a number, and the release that brought them.
NAMED_VERSIONS = {
    "GLIBC_ABI_DT_RELR": ("GLIBC", (2, 36)),
    "CXXABI_TM_1": ("CXXABI", (1, 3, 6)),
    "CXXABI_FLOAT128": ("CXXABI", (1, 3, 9)),
}
# The CXXABI version released with each GLIBCXX version (libstdc++ ABI policy and guidelines).
CXXABI_OF_GLIBCXX = {
    (3, 4, 21): (1, 3, 9),
    (3, 4, 22): (1, 3, 10),
    (3, 4, 23): (1, 3, 11),
    (3, 4, 26): (1, 3, 12),
    (3, 4, 29): (1, 3, 13),
    (3, 4, 31): (1, 3, 14),
    (3, 4, 33): (1, 3, 15),
    (3, 4, 34): (1, 3, 16),
}

Version = tuple[int, ...]


class ElfError(ValueError):
    """The file starts like an ELF file but cannot be read as one."""


@dataclass
class Elf:
    path: str
    machine: str = ""
    bits: int = 0
    needed: list[str] = field(default_factory=list)
    # (library, symbol version), in file order.
    versions: list[tuple[str, str]] = field(default_factory=list)
    # The symbols taken from Qt's private ABI, per entry of versions; None when the file does not
    # say which.
    private_symbols: dict[tuple[str, str], list[str]] | None = field(default_factory=dict)
    error: str = ""


@dataclass
class Limits:
    floors: dict[str, Version]
    forbid_qt_private: bool = False
    allow_qt_private: list[str] = field(default_factory=list)
    allow_needed: list[str] = field(default_factory=list)


def parse_version(text: str) -> Version:
    if not re.fullmatch(r"\d+(\.\d+)*", text):
        raise ValueError(f"not a dotted version: {text!r}")
    return tuple(int(part) for part in text.split("."))


def newer(version: Version, floor: Version) -> bool:
    """Compare numerically, missing parts counting as 0 (2.39 equals 2.39.0)."""
    size = max(len(version), len(floor))
    return version + (0,) * (size - len(version)) > floor + (0,) * (size - len(floor))


def dotted(version: Version) -> str:
    return ".".join(map(str, version))


def classify(name: str) -> tuple[str, Version | None, bool] | None:
    """Return (family, version, is Qt private) of a symbol version; None for other libraries'.

    The version is None for a glibc, libstdc++ or Qt version that has no known number, such as
    GLIBC_PRIVATE.
    """
    if name in NAMED_VERSIONS:
        return *NAMED_VERSIONS[name], False
    match = VERSION_RE.fullmatch(name)
    if match:
        return match[1], parse_version(match[2]), match[3] is not None
    family = name.partition("_")[0]
    return (family, None, False) if family in FAMILIES else None


def parse_elf(path: str, data: bytes) -> Elf:
    """Read the needed libraries and symbol versions of an ELF file of either size and endianness."""
    try:
        return _parse_elf(path, data)
    except (struct.error, IndexError, UnicodeDecodeError) as exc:
        raise ElfError(f"truncated or damaged ELF file ({exc})") from exc


def _parse_elf(path: str, data: bytes) -> Elf:
    size, order = data[4], data[5]
    if size not in (1, 2) or order not in (1, 2):
        raise ElfError("unknown ELF class or byte order")
    end = "<" if order == 1 else ">"
    wide = size == 2

    def read(layout: str, offset: int) -> tuple[int, ...]:
        return struct.unpack_from(end + layout, data, offset)

    machine = read("H", 18)[0]
    elf = Elf(path, MACHINES.get(machine, f"machine {machine}"), 64 if wide else 32)
    phoff, shoff = read("QQ" if wide else "II", 32 if wide else 28)
    phentsize, phnum, shentsize, shnum = read("4H", 54 if wide else 42)

    loads: list[tuple[int, int, int]] = []  # address, file offset, size in the file
    dynamic: tuple[int, int, int] | None = None
    for index in range(phnum):
        at = phoff + index * phentsize
        if wide:
            kind, _, offset, address, _, length = read("IIQQQQ", at)
        else:
            kind, offset, address, _, length = read("5I", at)
        if kind == PT_LOAD:
            loads.append((address, offset, length))
        elif kind == PT_DYNAMIC:
            dynamic = (address, offset, length)
    if dynamic is None or dynamic[2] == 0:
        return elf  # an object file or a static program
    symtab: tuple[int, int] | None = None  # file offset, size
    for index in range(shnum if shoff else 0):
        at = shoff + index * shentsize
        kind, _, address, offset, length = read("IQQQQ" if wide else "5I", at + 4)
        if kind == SHT_NOBITS and address == dynamic[0]:
            return elf  # separate debug information: the headers describe data that is not there
        if kind == SHT_DYNSYM:
            symtab = (offset, length)

    def offset_of(address: int) -> int:
        for start, offset, length in loads:
            if start <= address < start + length:
                return address - start + offset
        raise ElfError(f"address {address:#x} is in no loaded segment")

    entry = "qQ" if wide else "iI"
    step = struct.calcsize(end + entry)
    tags: dict[int, int] = {}
    needed: list[int] = []
    for at in range(dynamic[1], dynamic[1] + dynamic[2], step):
        tag, value = read(entry, at)
        if tag == 0:
            break
        if tag == DT_NEEDED:
            needed.append(value)
        else:
            tags[tag] = value
    if not needed and DT_VERNEED not in tags:
        return elf
    if DT_STRTAB not in tags or DT_STRSZ not in tags:
        raise ElfError("no dynamic string table")
    start = offset_of(tags[DT_STRTAB])
    strings = data[start : start + tags[DT_STRSZ]]

    def string(offset: int) -> str:
        stop = strings.find(b"\0", offset)
        if offset >= len(strings) or stop < 0:
            raise ElfError("a name lies outside the string table")
        return strings[offset:stop].decode()

    elf.needed = [string(offset) for offset in needed]
    private: dict[int, tuple[str, str]] = {}
    if DT_VERNEED in tags:
        at = offset_of(tags[DT_VERNEED])
        for _ in range(tags.get(DT_VERNEEDNUM, 0)):
            _, count, library, aux, following = read("HHIII", at)
            aux += at
            for _ in range(count):
                _, _, number, name, next_aux = read("IHHII", aux)
                elf.versions.append((string(library), string(name)))
                kind = classify(string(name))
                if kind and kind[2]:
                    private[number] = elf.versions[-1]
                aux += next_aux
            at += following
    if private and (symtab is None or DT_VERSYM not in tags):
        elf.private_symbols = None
    elif private and symtab:
        numbers = offset_of(tags[DT_VERSYM])
        size = 24 if wide else 16
        for index in range(symtab[1] // size):
            source = private.get(read("H", numbers + 2 * index)[0] & 0x7FFF)
            if source:
                symbol = string(read("I", symtab[0] + index * size)[0])
                elf.private_symbols.setdefault(source, []).append(symbol)
    return elf


def read_member(name: str, data: bytes, depth: int) -> Iterator[Elf]:
    """Yield the ELF file that data is, or every one in the archive that it is."""
    lowered = name.lower()
    if data.startswith(ELF_MAGIC):
        try:
            yield parse_elf(name, data)
        except ElfError as exc:
            yield Elf(name, error=str(exc))
        return
    if lowered.endswith(OPAQUE_SUFFIXES):
        yield Elf(name, error="cannot look inside this kind of file; pass its unpacked contents")
        return
    is_zip = zipfile.is_zipfile(io.BytesIO(data))
    is_tar = data.startswith(TAR_MAGICS) or data[257:262] == b"ustar"
    if not is_zip and not is_tar and not lowered.endswith(TAR_SUFFIXES + ZIP_SUFFIXES):
        return
    if depth >= MAX_DEPTH:
        yield Elf(name, error="archives nested too deep")
        return
    try:
        members = list(zip_members(data) if is_zip else tar_members(data))
    except ARCHIVE_ERRORS as exc:
        # A compressed file that is no archive (a .gz manual page) has nothing to look at.
        if lowered.endswith(TAR_SUFFIXES + ZIP_SUFFIXES):
            yield Elf(name, error=f"cannot read the archive ({exc})")
        return
    for member, content in members:
        yield from read_member(f"{name}!{member}", content, depth + 1)


def tar_members(data: bytes) -> Iterator[tuple[str, bytes]]:
    with tarfile.open(fileobj=io.BytesIO(data)) as archive:
        for member in archive:
            handle = archive.extractfile(member) if member.isreg() else None
            if handle is not None:
                yield member.name, handle.read()


def zip_members(data: bytes) -> Iterator[tuple[str, bytes]]:
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        for member in archive.infolist():
            if not member.is_dir():
                yield member.filename, archive.read(member)


def find_elfs(pattern: str) -> list[Elf]:
    """Return the ELF files of one `paths` entry: a file, a directory, an archive or a glob."""
    matches = [pattern] if os.path.lexists(pattern) else sorted(glob.glob(pattern, recursive=True))
    found: dict[str, Elf] = {}
    for match in matches:
        path = Path(match)
        if path.is_dir():
            files = sorted(
                Path(directory) / name
                for directory, _, names in os.walk(path)
                for name in names
                # A link's target is searched where it is, if it is part of what is shipped.
                if (Path(directory) / name).is_file() and not (Path(directory) / name).is_symlink()
            )
        else:
            files = [path]
        for file in files:
            for elf in read_member(file.as_posix(), file.read_bytes(), 0):
                found[elf.path] = elf
    return list(found.values())


def private_problem(elf: Elf, name: str, library: str, allowed: list[str]) -> str:
    """Return why a need of Qt's private ABI is not allowed, or nothing."""
    problem = f"{name} from {library} is Qt's private ABI"
    if elf.private_symbols is None:
        return f"{problem}, and without section headers its symbols are unknown"
    symbols = elf.private_symbols.get((library, name))
    if not symbols:
        return problem
    extra = [symbol for symbol in symbols if symbol not in allowed]
    more = f" and {len(extra) - MAX_SYMBOLS} more" if len(extra) > MAX_SYMBOLS else ""
    return f"{problem}: {', '.join(extra[:MAX_SYMBOLS])}{more}" if extra else ""


def problems_of(elf: Elf, limits: Limits) -> list[str]:
    """Return what makes the file unfit for the target, one text per cause."""
    if elf.error:
        return [elf.error]
    problems = []
    for library, name in dict.fromkeys(elf.versions):
        kind = classify(name)
        if kind is None:
            continue
        family, version, private = kind
        floor = limits.floors.get(family)
        if private and limits.forbid_qt_private:
            problem = private_problem(elf, name, library, limits.allow_qt_private)
            if problem:
                problems.append(problem)
        if floor is not None and version is None:
            problems.append(f"{name} from {library} has no version to compare with {dotted(floor)}")
        elif floor is not None and version is not None and newer(version, floor):
            problems.append(f"{name} from {library} is above {dotted(floor)}")
    if limits.allow_needed:
        for library in elf.needed:
            if not any(fnmatch.fnmatchcase(library, allowed) for allowed in limits.allow_needed):
                problems.append(f"needs {library}, which is not in allow-needed")
    return problems


def maxima(elf: Elf) -> dict[str, str]:
    """Return the newest version the file needs of each family; Qt says when the ABI is private."""
    best: dict[str, Version] = {}
    private = False
    for _, name in elf.versions:
        kind = classify(name)
        if kind is None or kind[1] is None:
            continue
        family, version, is_private = kind
        private = private or is_private
        if family not in best or newer(version, best[family]):
            best[family] = version
    shown = {family: dotted(version) for family, version in best.items()}
    if private:
        shown["Qt"] += " (private)"
    return shown


def render(title: str, elfs: list[Elf], limits: Limits, problems: dict[str, list[str]]) -> str:
    out = [f"## {title}", ""]
    out += ["| File | Machine | " + " | ".join(FAMILIES) + " | Result |"]
    out += ["| --- | --- |" + " ---: |" * len(FAMILIES) + " --- |"]
    floors = [dotted(limits.floors[f]) if f in limits.floors else "–" for f in FAMILIES]
    out.append("| **Newest allowed** | | " + " | ".join(floors) + " | |")
    for elf in elfs:
        best = maxima(elf)
        machine = f"{elf.machine}, {elf.bits}-bit" if elf.machine else "–"
        result = "❌ " + "; ".join(problems[elf.path]) if problems[elf.path] else "✅ passed"
        columns = " | ".join(best.get(f, "–") for f in FAMILIES)
        out.append(f"| {cell(elf.path)} | {machine} | {columns} | {cell(result)} |")
    return "\n".join(out) + "\n\n"


def parse_limits(args: argparse.Namespace) -> Limits:
    floors = {}
    for family, name in (("GLIBC", "glibc"), ("GLIBCXX", "glibcxx"), ("Qt", "qt")):
        value = getattr(args, name).strip()
        if value:
            try:
                floors[family] = parse_version(value)
            except ValueError as exc:
                raise ValueError(f"{name}: {exc}") from exc
    if "GLIBCXX" in floors:
        released = [abi for cxx, abi in CXXABI_OF_GLIBCXX.items() if not newer(cxx, floors["GLIBCXX"])]
        if released:
            floors["CXXABI"] = released[-1]
    if args.forbid_qt_private not in ("true", "false"):
        raise ValueError(f"forbid-qt-private must be true or false, not {args.forbid_qt_private!r}")
    forbid = args.forbid_qt_private == "true"
    allow_private = list_lines(args.allow_qt_private)
    if allow_private and not forbid:
        raise ValueError("allow-qt-private needs forbid-qt-private: true")
    limits = Limits(floors, forbid, allow_private, list_lines(args.allow_needed))
    if not (limits.floors or limits.forbid_qt_private or limits.allow_needed):
        raise ValueError("nothing to check: set glibc, glibcxx, qt, forbid-qt-private or allow-needed")
    return limits


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--paths", required=True, help="newline list of files, directories, archives or globs"
    )
    parser.add_argument("--glibc", default="", help="newest GLIBC_ version allowed")
    parser.add_argument("--glibcxx", default="", help="newest GLIBCXX_ version allowed")
    parser.add_argument("--qt", default="", help="newest Qt_ version allowed")
    parser.add_argument("--forbid-qt-private", default="false", help="true or false")
    parser.add_argument("--allow-qt-private", default="", help="newline list of symbols, as in the file")
    parser.add_argument("--allow-needed", default="", help="newline list of sonames; empty: any")
    parser.add_argument("--title", default="ELF floor")
    parser.add_argument("--summary", default=os.environ.get("GITHUB_STEP_SUMMARY"))
    args = parser.parse_args(argv)
    try:
        limits = parse_limits(args)
        patterns = list_lines(args.paths)
        if not patterns:
            raise ValueError("paths is empty")
    except ValueError as exc:
        print(f"::error::elf-floor: {escape_data(str(exc))}")
        return 2
    failed = False
    found: dict[str, Elf] = {}
    for pattern in patterns:
        elfs = find_elfs(pattern)
        if not elfs:
            failed = True
            print(f"::error title=ELF floor::{escape_data(pattern)}: no ELF file found there")
        found |= {elf.path: elf for elf in elfs}
    problems = {path: problems_of(elf, limits) for path, elf in found.items()}
    for path, causes in problems.items():
        if causes:
            failed = True
            print(f"::error title=ELF floor::{escape_data(path + ': ' + '; '.join(causes))}")
    text = render(args.title, list(found.values()), limits, problems)
    if args.summary:
        with open(args.summary, "a", encoding="utf-8") as handle:
            handle.write(text)
    sys.stdout.write(text)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
