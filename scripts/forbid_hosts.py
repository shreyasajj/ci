"""Fail when a file of the repository mentions a host that must not be depended on.

Every git-tracked text file counts, comments included: workflows, shell, Dockerfiles, compose
files, Python, CMake, TOML, YAML, JSON and any other source. Only documentation is left out (see
is_documentation), binary files, symbolic links and submodules. Outside a git repository the
directory is walked instead.

An entry with a slash is a path of the repository, to forbid using, from elsewhere, the files that
are allowed to mention a host.
"""

import argparse
import os
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from annotations import escape_data, escape_property, list_lines
from markdown import cap_lines, cell

HOST_RE = re.compile(r"[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+")
DOC_SUFFIXES = {".md", ".markdown", ".mdx", ".rst", ".adoc", ".asciidoc"}
DOC_NAMES = {"license", "licence", "copying", "notice", "authors", "changelog", "changes", "readme"}
DOC_DIRS = {"doc", "docs"}
DOC_DIR_SUFFIXES = {".txt", ".html", ".svg"}
# A key of a YAML mapping, to find the guard's own settings in a workflow.
SETTING_RE = re.compile(r"^(\s*(?:-\s+)?)([\w-]+):(?:\s+(.*))?$")
MAX_ROWS = 200


@dataclass
class Hit:
    path: str
    line: int
    host: str
    text: str


def parse_hosts(text: str) -> list[str]:
    """Return the lower-cased host names and repository paths of a newline list.

    Raise ValueError on anything else. A path has a slash and loses a leading `./` and a
    trailing `/`.
    """
    hosts = []
    for entry in list_lines(text):
        host = entry.lower()
        if "/" in host:
            host = host.removeprefix("./").strip("/")
            if not host or ":" in host or HOST_RE.fullmatch(host.split("/")[0]):
                raise ValueError(f"give a host without scheme and path, or a repository path: {entry!r}")
        elif not HOST_RE.fullmatch(host):
            raise ValueError(f"not a host name (a repository path needs a slash): {entry!r}")
        if host not in hosts:
            hosts.append(host)
    if not hosts:
        raise ValueError("no host names given")
    return hosts


def host_pattern(hosts: list[str]) -> re.Pattern[str]:
    """Match any of the hosts, and its subdomains, as a whole host name in any case.

    A longer name (`xhost`, `x-host`, `host.other`) is another host. A dash that does not continue
    a name does not hide the host, as in the shell's `${MIRROR:-host}`. Paths match the same way.
    """
    names = "|".join(re.escape(h) for h in sorted(hosts, key=len, reverse=True))
    return re.compile(
        rf"(?<![a-z0-9])(?<![a-z0-9]-)({names})(?![a-z0-9])(?!-+[a-z0-9])(?!\.[a-z0-9])", re.IGNORECASE
    )


def glob_pattern(glob: str) -> re.Pattern[str]:
    """Translate a path glob: `*` and `?` stay within a directory, `**` crosses directories."""
    if glob.endswith("/"):
        glob += "**"
    out = ""
    for part in re.split(r"(\*\*/|\*\*|\*|\?)", glob.removeprefix("./")):
        out += {"**/": "(?:.*/)?", "**": ".*", "*": "[^/]*", "?": "[^/]"}.get(part, re.escape(part))
    return re.compile(out)


def is_documentation(path: str) -> bool:
    """Tell documentation, by name, from files that something may run or read."""
    pure = PurePosixPath(path)
    suffix = pure.suffix.lower()
    if suffix in DOC_SUFFIXES:
        return True
    if suffix in {"", ".txt"} and pure.name.lower().removesuffix(".txt") in DOC_NAMES:
        return True
    return suffix in DOC_DIR_SUFFIXES and any(part.lower() in DOC_DIRS for part in pure.parts[:-1])


def list_files(root: Path) -> tuple[list[str], bool]:
    """Return the files under root, relative to it, and whether git listed them."""
    # The checkout can belong to another user (a container job), which git refuses by default.
    command = ["git", "-c", "safe.directory=*", "-c", "core.fsmonitor=false", "ls-files", "-z"]
    try:
        done = subprocess.run(command, cwd=root, capture_output=True, check=True)
    except (OSError, subprocess.CalledProcessError):
        found = []
        for directory, names, files in os.walk(root):
            names[:] = [n for n in names if n != ".git"]
            found += [(Path(directory) / f).relative_to(root).as_posix() for f in files]
        return sorted(found), False
    return sorted({os.fsdecode(name) for name in done.stdout.split(b"\0") if name}), True


def read_text(path: Path) -> str | None:
    """Return the file's text; None for a binary file and for what is not a regular file."""
    if path.is_symlink() or not path.is_file():
        return None
    data = path.read_bytes()
    if b"\0" in data[:8000]:
        return None
    return data.decode("utf-8", errors="replace")


def setting_lines(path: str, text: str, own: set[str]) -> set[int]:
    """Return the lines of a workflow or action that only configure this guard.

    They are the values of `forbid-hosts:` and `forbid-hosts-allow:`, or of `hosts:` and `allow:`
    in a file that uses the action, and count only while they hold nothing but an entry of own.
    """
    if not path.endswith((".yml", ".yaml")):
        return set()
    keys = {"forbid-hosts", "forbid-hosts-allow"}
    if "actions/forbid-hosts" in text:
        keys |= {"hosts", "allow"}
    found: set[int] = set()
    indent: int | None = None
    for number, line in enumerate(text.splitlines(), start=1):
        match = SETTING_RE.match(line)
        if match and match[2] in keys:
            indent = len(match[1])
            value = match[3] or ""
        elif indent is not None and line.strip():
            if len(line) - len(line.lstrip()) <= indent:
                indent = None
                continue
            value = line
        else:
            continue
        if re.sub(r"\s#.*", "", value).strip().strip("\"'") in own:
            found.add(number)
    return found


def scan(path: str, text: str, hosts: list[str], own: set[str] = frozenset()) -> list[Hit]:
    """Return the first mention of each host on each line."""
    lowered = text.lower()
    if not any(host in lowered for host in hosts):
        return []
    pattern = host_pattern(hosts)
    settings = setting_lines(path, text, own)
    hits = []
    for number, line in enumerate(text.splitlines(), start=1):
        if number in settings:
            continue
        # `${NAME-default}`: the dash is the shell's, not the host's.
        shown = re.sub(r"(\$\{\w+)-", r"\1:-", line)
        for host in dict.fromkeys(m.lower() for m in pattern.findall(shown)):
            hits.append(Hit(path, number, host, line.strip()))
    return hits


def render(title: str, hosts: list[str], hits: list[Hit], scanned: int, allowed: dict[str, int]) -> str:
    out = [f"## {title}", ""]
    names = ", ".join(f"`{h}`" for h in hosts)
    if hits:
        out += [f"❌ Mentions of {names}: {len(hits)}, in {scanned} files scanned.", ""]
        out += ["| File | Line | Forbidden | Text |", "| --- | ---: | --- | --- |"]
        rows = [f"| {cell(h.path)} | {h.line} | {h.host} | {cell(h.text[:200])} |" for h in hits]
        out += cap_lines(rows, MAX_ROWS, f"\n… {len(hits) - MAX_ROWS} more; the job log has them all.")
    else:
        out.append(f"✅ {scanned} files, none mentions {names}.")
    if allowed:
        out += ["", "Allowed to mention them: " + ", ".join(f"{cell(p)} ({n})" for p, n in allowed.items())]
    return "\n".join(out) + "\n\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--hosts", required=True, help="newline list of host names, or paths")
    parser.add_argument("--allow", default="", help="newline list of path globs that may mention them")
    parser.add_argument("--root", default=".", help="directory to scan; the globs are relative to it")
    parser.add_argument("--title", default="Forbidden hosts")
    parser.add_argument("--workspace", default=os.environ.get("GITHUB_WORKSPACE", "."))
    parser.add_argument("--summary", default=os.environ.get("GITHUB_STEP_SUMMARY"))
    args = parser.parse_args(argv)
    root = Path(args.root)
    try:
        hosts = parse_hosts(args.hosts)
        if not root.is_dir():
            raise ValueError(f"no such directory: {args.root}")
    except ValueError as exc:
        print(f"::error::forbid-hosts: {escape_data(str(exc))}")
        return 2
    globs = {glob: glob_pattern(glob) for glob in list_lines(args.allow)}
    own = {*list_lines(args.hosts), *globs}
    files, tracked = list_files(root)
    if not files:
        print(f"::error::forbid-hosts: no files to scan in {escape_data(args.root)}; is it checked out?")
        return 2
    for glob, pattern in globs.items():
        if not any(pattern.fullmatch(path) for path in files):
            print(f"::warning::forbid-hosts: the allowed path {escape_data(glob)} matches no file")
    hits: list[Hit] = []
    allowed: dict[str, int] = {}
    scanned = 0
    for path in files:
        text = None if is_documentation(path) else read_text(root / path)
        if text is None:
            continue
        scanned += 1
        found = scan(path, text, hosts, own)
        if found and any(pattern.fullmatch(path) for pattern in globs.values()):
            allowed[path] = len(found)
        else:
            hits += found
    source = "git-tracked files" if tracked else "files (not a git repository, so all of them)"
    print(f"Scanned {scanned} of {len(files)} {source} for {', '.join(hosts)}")
    prefix = os.path.relpath(root.resolve(), Path(args.workspace).resolve())
    for hit in hits:
        shown = os.path.normpath(os.path.join(prefix, hit.path))
        message = f"{hit.host} must not be used here: {hit.text[:200]}"
        print(f"::error file={escape_property(shown)},line={hit.line}::{escape_data(message)}")
    text = render(args.title, hosts, hits, scanned, allowed)
    if args.summary:
        with open(args.summary, "a", encoding="utf-8") as handle:
            handle.write(text)
    else:
        sys.stdout.write(text)
    return 1 if hits else 0


if __name__ == "__main__":
    sys.exit(main())
