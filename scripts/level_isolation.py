"""Run a test level's command apart from the other levels of the same job.

The command gets a HOME, XDG directories, XDG_RUNTIME_DIR and TMPDIR of its own, no session bus or
display of the job, and a process session of its own. Coverage counters (*.gcda) an earlier level
left under the directory are removed before it, and processes it left running are stopped after it.
The directories are made under /tmp with a short name, because the path of a Unix socket, which
tests like to put there, may have 107 characters at most; they are removed at the end.
"""

from __future__ import annotations

import argparse
import contextlib
import ctypes
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from collections.abc import Mapping
from pathlib import Path

UNSET = ("DBUS_SESSION_BUS_ADDRESS", "DISPLAY", "WAYLAND_DISPLAY", "XAUTHORITY")
# Seconds left-over processes get to end after SIGTERM, and again after SIGKILL.
GRACE = 5.0
PR_SET_CHILD_SUBREAPER = 36


def runner() -> str:
    """The processors and the memory of the machine, for the log."""
    try:
        memory = f"{os.sysconf('SC_PAGE_SIZE') * os.sysconf('SC_PHYS_PAGES') / 2**30:.1f} GiB memory"
    except (ValueError, OSError):
        memory = "unknown memory"
    return f"runner: {os.cpu_count()} CPUs, {memory}"


def environment(base: Mapping[str, str], root: Path) -> dict[str, str]:
    """base with the level's own directories, made under root, and without the job's session."""
    home = root / "home"
    own = {
        "HOME": home,
        "XDG_RUNTIME_DIR": root / "runtime",
        "TMPDIR": root / "tmp",
        "XDG_CONFIG_HOME": home / ".config",
        "XDG_CACHE_HOME": home / ".cache",
        "XDG_DATA_HOME": home / ".local" / "share",
        "XDG_STATE_HOME": home / ".local" / "state",
    }
    for path in own.values():
        path.mkdir(mode=0o700, parents=True)
    env = {name: value for name, value in base.items() if name not in UNSET}
    # The checkout is trusted (safe.directory) in the job's own configuration.
    if "HOME" in base:
        env.setdefault("GIT_CONFIG_GLOBAL", os.path.join(base["HOME"], ".gitconfig"))
    return env | {name: str(path) for name, path in own.items()}


def reset_counters(directory: Path) -> int:
    """Remove the gcov counters below directory, so a level reports only what it ran itself."""
    counters = list(directory.rglob("*.gcda"))
    for path in counters:
        path.unlink()
    return len(counters)


def leftovers(session: int, ancestor: int, proc: Path = Path("/proc")) -> dict[int, str]:
    """The running processes of the session and the other descendants of ancestor, by pid."""
    parents, names, found = {}, {}, set()
    for entry in proc.glob("[0-9]*"):
        try:
            text = (entry / "stat").read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        # pid (name) state parent group session ...; the name may hold spaces and parentheses.
        head, _, tail = text.rpartition(")")
        state, parent, _, member = tail.split()[:4]
        pid = int(entry.name)
        parents[pid] = int(parent)
        if state != "Z":
            names[pid] = head.partition("(")[2]
        if int(member) == session:
            found.add(pid)
    for pid, above in parents.items():
        while above in parents and above != ancestor:
            above = parents[above]
        if above == ancestor:
            found.add(pid)
    return {pid: names[pid] for pid in sorted(found) if pid in names}


def reap() -> None:
    """Collect the ended children, so that a container without an init keeps no zombies."""
    with contextlib.suppress(ChildProcessError):
        while os.waitpid(-1, os.WNOHANG)[0]:
            pass


def stop(level: str, session: int) -> None:
    """Stop what the level left running, and name it in a warning."""
    left = leftovers(session, os.getpid())
    reap()
    if not left:
        return
    listed = ", ".join(f"{' '.join(name.split())} ({pid})" for pid, name in left.items())
    print(f"::warning::the {level} level left processes running, stopped now: {listed}", flush=True)
    for number in (signal.SIGTERM, signal.SIGKILL):
        for pid in left:
            with contextlib.suppress(ProcessLookupError):
                os.kill(pid, number)
        end = time.monotonic() + GRACE
        while (left := leftovers(session, os.getpid())) and time.monotonic() < end:
            time.sleep(0.1)
        reap()
        if not left:
            return


def run(level: str, directory: str, command: str) -> int:
    """Run the command as test-level does, but isolated; its exit status as a shell gives it."""
    if not os.path.isdir(directory):
        print(f"::error::working-directory is not usable: {directory}")
        return 1
    if removed := reset_counters(Path(directory)):
        print(f"Removed {removed} coverage counter file(s) (*.gcda) left by an earlier step.", flush=True)
    if sys.platform == "linux":
        # A daemon that leaves the session becomes a child of this process, so it is found too.
        ctypes.CDLL(None).prctl(PR_SET_CHILD_SUBREAPER, 1, 0, 0, 0)
    root = tempfile.mkdtemp(prefix=f"ci-{level}-", dir="/tmp")
    try:
        process = subprocess.Popen(
            ["bash", "-eo", "pipefail", "-c", command],
            cwd=directory,
            env=environment(os.environ, Path(root)),
            start_new_session=True,
        )
        status = process.wait()
        stop(level, process.pid)
    finally:
        shutil.rmtree(root, ignore_errors=True)
    return status if status >= 0 else 128 - status


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--capacity", action="store_true", help="only print the machine's size")
    parser.add_argument("--level", default="level")
    parser.add_argument("--directory", default=".")
    parser.add_argument("--command", default="")
    args = parser.parse_args(argv)
    if args.capacity:
        print(runner())
        return 0
    return run(args.level, args.directory, args.command)


if __name__ == "__main__":
    sys.exit(main())
