import os
import runpy
import stat
import subprocess
import sys
import time
from pathlib import Path

import level_isolation
import pytest
from level_isolation import environment, leftovers, main, reset_counters, runner

linux = pytest.mark.skipif(sys.platform != "linux", reason="reads /proc")


def test_environment_gets_its_own_directories(tmp_path):
    base = {
        "HOME": "/github/home",
        "PATH": "/usr/bin",
        "XDG_RUNTIME_DIR": "/tmp/shared",
        "XDG_CACHE_HOME": "/github/home/.cache",
        "DBUS_SESSION_BUS_ADDRESS": "unix:path=/run/bus",
        "DISPLAY": ":0",
        "WAYLAND_DISPLAY": "wayland-0",
        "XAUTHORITY": "/x",
    }
    env = environment(base, tmp_path)
    home = tmp_path / "home"
    assert env == {
        "HOME": str(home),
        "PATH": "/usr/bin",
        "XDG_RUNTIME_DIR": str(tmp_path / "runtime"),
        "TMPDIR": str(tmp_path / "tmp"),
        "XDG_CONFIG_HOME": str(home / ".config"),
        "XDG_CACHE_HOME": str(home / ".cache"),
        "XDG_DATA_HOME": str(home / ".local/share"),
        "XDG_STATE_HOME": str(home / ".local/state"),
        "GIT_CONFIG_GLOBAL": "/github/home/.gitconfig",
    }
    for name in ("HOME", "XDG_RUNTIME_DIR", "TMPDIR", "XDG_CONFIG_HOME", "XDG_STATE_HOME"):
        assert stat.S_IMODE(os.stat(env[name]).st_mode) == 0o700
    assert base["HOME"] == "/github/home"


def test_environment_keeps_a_git_config_already_chosen(tmp_path):
    assert (
        environment({"HOME": "/h", "GIT_CONFIG_GLOBAL": "/etc/g"}, tmp_path)["GIT_CONFIG_GLOBAL"] == "/etc/g"
    )
    (tmp_path / "other").mkdir()
    assert "GIT_CONFIG_GLOBAL" not in environment({}, tmp_path / "other")


def test_reset_counters(tmp_path):
    (tmp_path / "build/a").mkdir(parents=True)
    (tmp_path / "build/a/x.gcda").write_text("counts")
    (tmp_path / "build/a/x.gcno").write_text("graph")
    assert reset_counters(tmp_path) == 1
    assert [path.name for path in tmp_path.rglob("x.*")] == ["x.gcno"]
    assert reset_counters(tmp_path) == 0


def process(proc, pid, name, parent, session, state="S"):
    (proc / str(pid)).mkdir()
    (proc / str(pid) / "stat").write_text(f"{pid} ({name}) {state} {parent} {pid} {session} 0 -1")


def test_leftovers(tmp_path):
    process(tmp_path, 10, "python3", 1, 5)
    process(tmp_path, 20, "sleep (odd) name", 10, 20)  # the session's
    process(tmp_path, 21, "daemon", 10, 21)  # left the session, still a descendant
    process(tmp_path, 22, "child", 21, 21)
    process(tmp_path, 23, "gone", 10, 20, "Z")
    process(tmp_path, 30, "other", 1, 5)
    (tmp_path / "40").mkdir()  # ended while it was read
    (tmp_path / "self").mkdir()
    assert leftovers(20, 10, tmp_path) == {20: "sleep (odd) name", 21: "daemon", 22: "child"}
    assert leftovers(20, 10, tmp_path / "missing") == {}


def test_runner():
    text = runner()
    assert text.startswith("runner: ") and "CPUs" in text


def test_runner_without_memory_figures(monkeypatch):
    def refuse(name):
        raise ValueError(name)

    monkeypatch.setattr(level_isolation.os, "sysconf", refuse)
    assert "unknown memory" in runner()


def test_main_prints_the_capacity(capsys):
    assert main(["--capacity"]) == 0
    assert "CPUs" in capsys.readouterr().out


def test_main_runs_the_command_isolated(tmp_path, capfd, monkeypatch):
    monkeypatch.setenv("DISPLAY", ":7")
    (tmp_path / "old.gcda").write_text("counts")
    command = 'pwd; echo "home=$HOME display=${DISPLAY:-none}"; test ! -e old.gcda; false | true'
    assert main(["--level", "unit", "--directory", str(tmp_path), "--command", command]) == 1
    captured = capfd.readouterr()
    lines = captured.out.splitlines()
    assert lines[0] == "Removed 1 coverage counter file(s) (*.gcda) left by an earlier step."
    assert lines[1] == os.path.realpath(tmp_path)
    home = lines[2].removeprefix("home=").split(" ")[0]
    assert lines[2].endswith("display=none")
    assert Path(home).name == "home" and "ci-unit-" in home
    assert not os.path.exists(home)


def test_main_reports_a_signal_and_a_missing_directory(tmp_path, capfd):
    arguments = ["--level", "unit", "--directory"]
    assert main([*arguments, str(tmp_path), "--command", "kill -KILL $$"]) == 137
    assert main([*arguments, str(tmp_path / "none"), "--command", "true"]) == 1
    assert "::error::working-directory is not usable" in capfd.readouterr().out


def test_reap_collects_every_ended_child(monkeypatch):
    ended = [(51, 0), (52, 9), (0, 0)]
    monkeypatch.setattr(level_isolation.os, "waitpid", lambda *_: ended.pop(0))
    level_isolation.reap()
    assert ended == []


def test_stop_without_processes(capsys):
    level_isolation.stop("unit", 10**9)
    assert capsys.readouterr().out == ""


def test_stop_asks_first_then_kills(monkeypatch, capsys):
    """The stubborn process ignores SIGTERM; the other one ends on it."""
    alive = {51: "polite", 52: "stubborn\n::error::x"}
    sent = []

    def kill(pid, number):
        sent.append((pid, number))
        if pid == 51 or number == level_isolation.signal.SIGKILL:
            del alive[pid]
        if pid == 51:
            raise ProcessLookupError(pid)

    monkeypatch.setattr(level_isolation, "leftovers", lambda *_: dict(alive))
    monkeypatch.setattr(level_isolation.os, "kill", kill)
    monkeypatch.setattr(level_isolation, "GRACE", 0.2)
    level_isolation.stop("unit", 50)
    term, sigkill = level_isolation.signal.SIGTERM, level_isolation.signal.SIGKILL
    assert sent == [(51, term), (52, term), (52, sigkill)]
    out = capsys.readouterr().out
    assert (
        out
        == "::warning::the unit level left processes running, stopped now: polite (51), stubborn ::error::x (52)\n"
    )


@linux
def test_main_stops_what_the_command_left(tmp_path):
    """One child in the session, one that left it; run in a process of its own, as in a job."""
    command = "sleep 300 & echo $! > a; setsid sleep 301 & sleep 0.5; pgrep -f 'sleep 301' > b || true"
    script = Path(level_isolation.__file__)
    started = time.monotonic()
    done = subprocess.run(
        [sys.executable, script, "--level", "unit", "--directory", tmp_path, "--command", command],
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    assert time.monotonic() - started < 60
    assert "::warning::the unit level left processes running" in done.stdout
    pid = (tmp_path / "a").read_text().strip()
    assert f"sleep ({pid})" in done.stdout
    assert done.stdout.count("sleep (") == 2
    assert not os.path.exists(f"/proc/{pid}")


def test_script_entry_point(monkeypatch):
    monkeypatch.setattr("sys.argv", ["level_isolation.py", "--capacity"])
    with pytest.raises(SystemExit) as exit_info:
        runpy.run_path(level_isolation.__file__, run_name="__main__")
    assert exit_info.value.code == 0
