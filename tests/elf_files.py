"""Builds small ELF files for the tests: the headers, the dynamic segment and what it points to."""

import struct
from dataclasses import dataclass, field

BASE = 0x10000  # the segment's address, so an address is never also a file offset


@dataclass
class ElfSpec:
    # (library, [symbol version, ...])
    versions: list[tuple[str, list[str]]] = field(default_factory=list)
    needed: list[str] | None = None  # default: the libraries of versions
    # (symbol, its version or "")
    symbols: list[tuple[str, str]] = field(default_factory=list)
    bits: int = 64
    order: str = "<"
    machine: int = 62
    sections: bool = True
    dynamic: bool = True
    debug_only: bool = False
    end_tag: bool = True
    drop_tags: tuple[int, ...] = ()
    tags: dict[int, int] = field(default_factory=dict)  # replaces the value of a tag


def make_elf(spec: ElfSpec) -> bytes:
    wide, end = spec.bits == 64, spec.order

    def pack(layout: str, *values: int) -> bytes:
        return struct.pack(end + layout, *values)

    strings = bytearray(b"\0")

    def string(text: str) -> int:
        strings.extend(text.encode() + b"\0")
        return len(strings) - len(text.encode()) - 1

    numbers: dict[str, int] = {}
    verneed = b""
    for position, (library, names) in enumerate(spec.versions):
        aux = b""
        for index, name in enumerate(names):
            numbers[name] = len(numbers) + 2
            following = 16 if index < len(names) - 1 else 0
            aux += pack("IHHII", 0, 0, numbers[name], string(name), following)
        last = position == len(spec.versions) - 1
        verneed += pack("HHIII", 1, len(names), string(library), 16, 0 if last else 16 + len(aux)) + aux

    needed = [library for library, _ in spec.versions] if spec.needed is None else spec.needed
    needed_at = [string(library) for library in needed]
    symbols = [("", ""), *spec.symbols]
    dynsym = b""
    for name, _ in symbols:
        at = string(name) if name else 0
        dynsym += pack("IBBHQQ", at, 0, 0, 0, 0, 0) if wide else pack("IIIBBH", at, 0, 0, 0, 0, 0)
    # The high bit marks a hidden version; it is not part of the number.
    versym = b"".join(pack("H", numbers[v] | 0x8000 if v else 1) for _, v in symbols)

    ehsize, phentsize, shentsize = (64, 56, 64) if wide else (52, 32, 40)
    parts, offsets, at = [bytes(strings), dynsym, versym, verneed], [], ehsize + 2 * phentsize
    body = b""
    for part in parts:
        offsets.append(at)
        padded = part + b"\0" * (-len(part) % 8)
        body += padded
        at += len(padded)
    str_at, sym_at, ver_at, need_at = offsets
    tags = [(1, value) for value in needed_at] + [
        (5, BASE + str_at),
        (10, len(strings)),
        (6, BASE + sym_at),
        (0x6FFFFFF0, BASE + ver_at),
    ]
    if spec.versions:
        tags += [(0x6FFFFFFE, BASE + need_at), (0x6FFFFFFF, len(spec.versions))]
    tags += [(0, 0), (0, 0)] if spec.end_tag else []
    tags = [(tag, spec.tags.get(tag, value)) for tag, value in tags if tag not in spec.drop_tags]
    dynamic = b"".join(pack("qQ" if wide else "iI", tag, value) for tag, value in tags)
    dyn_at = at
    size = dyn_at + len(dynamic)

    def segment(kind: int, offset: int, length: int) -> bytes:
        address = BASE + offset
        if wide:
            return pack("IIQQQQQQ", kind, 4, offset, address, address, length, length, 8)
        return pack("8I", kind, offset, address, address, length, length, 4, 8)

    def section(kind: int, offset: int, length: int) -> bytes:
        layout = "IIQQQQIIQQ" if wide else "10I"
        return pack(layout, 0, kind, 0, BASE + offset if kind else 0, offset, length, 0, 0, 8, 0)

    segments = segment(1, 0, size) + segment(2 if spec.dynamic else 4, dyn_at, len(dynamic))
    sections = b""
    if spec.sections:
        sections = section(0, 0, 0) + section(11, sym_at, len(dynsym))
        sections += section(8 if spec.debug_only else 6, dyn_at, len(dynamic))
    ident = b"\x7fELF" + bytes([2 if wide else 1, 1 if end == "<" else 2, 1]) + b"\0" * 9
    header = ident + pack(
        "HHIQQQIHHHHHH" if wide else "HHIIIIIHHHHHH",
        *(3, spec.machine, 1, 0, ehsize, size if spec.sections else 0, 0),
        *(ehsize, phentsize, 2, shentsize, len(sections) // shentsize, 0),
    )
    return header + segments + body + dynamic + sections
