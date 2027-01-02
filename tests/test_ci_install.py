"""scripts/ci_install.sh with a package manager that does what a test tells it, and who calls it."""

import re
import shutil
import subprocess
import time
from pathlib import Path

import pytest
from workflow_files import ROOT, inputs

SCRIPT = ROOT / "scripts/ci_install.sh"
SLOW = (
    ">>> Curl error (28): Timeout was reached for http://slow.example/fedora/a.rpm "
    "[Operation too slow. Less than 204800 bytes/sec transferred the last 10 seconds]"
)
# All the script runs; the system the tests run on has a package manager of its own.
TOOLS = (
    *("sh", "cat", "chmod", "cp", "date", "grep", "id", "mkdir", "mktemp", "rm", "sed"),
    *("sleep", "sort", "tee", "timeout", "touch", "uniq"),
)
PROGRAMS = {"apt": "apt-get", "xbps": "xbps-install"}
DOWNLOADS = {
    "dnf": "*--downloadonly*",
    "apk": "*'cache download'*",
    "apt": "*--download-only*",
    "pacman": "-Syuw*",
    "zypper": "*--download-only*",
    "xbps": "-SDy*",
}
OTHERS = [manager for manager in DOWNLOADS if manager != "dnf"]
LISTED = "mirror+file:/etc/apt/ci-mirrors.txt"
# What the images have, and the same with the second mirror first.
IMAGES = {
    "alpine": (
        "apk",
        "etc/apk/repositories",
        "https://cdn.alpinelinux.org/v3.25/main\nhttps://cdn.alpinelinux.org/v3.25/community\n",
        (
            "https://mirrors.edge.kernel.org/alpine/v3.25/main\n"
            "https://mirrors.edge.kernel.org/alpine/v3.25/community\n"
        ),
    ),
    "opensuse": (
        "zypper",
        "etc/zypp/repos.d/a.repo",
        (
            "[a]\nbaseurl=http://download.opensuse.org/tumbleweed/repo/oss/\n"
            "[b]\nbaseurl=http://codecs.opensuse.org/openh264/openSUSE_Tumbleweed\n"
        ),
        (
            "[a]\nbaseurl=http://cdn.opensuse.org/tumbleweed/repo/oss/\n"
            "[b]\nbaseurl=http://codecs.opensuse.org/openh264/openSUSE_Tumbleweed\n"
        ),
    ),
    "arch": (
        "pacman",
        "etc/pacman.d/mirrorlist",
        "",
        (
            "Server = https://geo.mirror.pkgbuild.com/$repo/os/$arch\n"
            "Server = https://mirrors.edge.kernel.org/archlinux/$repo/os/$arch\n"
            "Server = https://fastly.mirror.pkgbuild.com/$repo/os/$arch\n"
        ),
    ),
    "void": (
        "xbps",
        "etc/xbps.d/00-repository-main.conf",
        "",
        "repository=https://repo-fastly.voidlinux.org/current\n",
    ),
    "ubuntu": (
        "apt",
        "etc/apt/sources.list.d/ubuntu.sources",
        "URIs: http://archive.ubuntu.com/ubuntu/\nURIs: http://security.ubuntu.com/ubuntu/\n",
        f"URIs: {LISTED}\n" * 2,
    ),
    "ubuntu-ports": (
        "apt",
        "etc/apt/sources.list.d/ubuntu.sources",
        "URIs: http://ports.ubuntu.com/ubuntu-ports/\n",
        f"URIs: {LISTED}\n",
    ),
    "ubuntu-22.04": (
        "apt",
        "etc/apt/sources.list",
        (
            "deb http://archive.ubuntu.com/ubuntu/ jammy main\n"
            "deb http://security.ubuntu.com/ubuntu/ jammy-security main\n"
        ),
        f"deb {LISTED} jammy main\ndeb {LISTED} jammy-security main\n",
    ),
    "debian": (
        "apt",
        "etc/apt/sources.list.d/debian.sources",
        "URIs: http://deb.debian.org/debian\nURIs: http://deb.debian.org/debian-security\n",
        f"URIs: {LISTED}\nURIs: http://deb.debian.org/debian-security\n",
    ),
    "debian-11": (
        "apt",
        "etc/apt/sources.list",
        (
            "deb http://deb.debian.org/debian bullseye main\n"
            "deb http://deb.debian.org/debian-security bullseye-security main\n"
        ),
        f"deb {LISTED} bullseye main\ndeb http://deb.debian.org/debian-security bullseye-security main\n",
    ),
}
ABANDONED = {
    "alpine": "https://cdn.alpinelinux.org",
    "opensuse": "http://download.opensuse.org",
    "arch": "https://fastly.mirror.pkgbuild.com",
    "void": "https://repo-default.voidlinux.org",
    "ubuntu": "http://archive.ubuntu.com/ubuntu",
    "ubuntu-ports": "http://ports.ubuntu.com/ubuntu-ports",
    "ubuntu-22.04": "http://archive.ubuntu.com/ubuntu",
    "debian": "http://deb.debian.org/debian",
    "debian-11": "http://deb.debian.org/debian",
}
SPECIAL = {
    # It names no other mirror.
    "chimera": ("apk", "lib/apk/repositories.d/01-repo-main.list", "", ""),
    "runner": ("apt", "etc/apt/sources.list.d/ubuntu.sources", "URIs: mirror+file:/etc/apt/its.txt\n", ""),
    "another": ("apt", "etc/apt/sources.list", "deb http://mirror.example/ubuntu noble main\n", ""),
}
IMAGE_OF = {"apk": "alpine", "zypper": "opensuse", "pacman": "arch", "xbps": "void", "apt": "ubuntu"}


@pytest.fixture
def run(tmp_path):
    def run(
        download="true",
        install="true",
        manager="dnf",
        image="",
        update="true",
        args=("a", "b"),
        script=SCRIPT,
        **env,
    ):
        programs = tmp_path / "bin"
        programs.mkdir(exist_ok=True)
        for tool in TOOLS:
            if not (programs / tool).exists():
                (programs / tool).symlink_to(shutil.which(tool))
        if manager:
            program = programs / PROGRAMS.get(manager, manager)
            program.write_text(
                f'#!/bin/sh\necho "$*" >>{tmp_path}/calls\n'
                f'case "$*" in\n*clean*) ;;\n*update*) {update} ;;\n'
                f"{DOWNLOADS[manager]}) {download} ;;\n*) {install} ;;\nesac\n"
            )
            program.chmod(0o755)
        if manager and manager != "dnf":
            _, path, text, _ = {**IMAGES, **SPECIAL}[image or IMAGE_OF[manager]]
            (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
            (tmp_path / path).write_text(text)
        env = {
            "PATH": str(programs),
            "CI_INSTALL_ROOT": str(tmp_path),
            "CI_PAUSE_SECONDS": "0",
            **{f"CI_{name}": str(value) for name, value in env.items()},
        }
        calls = tmp_path / "calls"
        calls.unlink(missing_ok=True)
        done = subprocess.run(
            [programs / "sh", script, *args], check=False, env=env, capture_output=True, text=True, timeout=60
        )
        return done, calls.read_text().splitlines() if calls.exists() else []

    return run


def settings(tmp_path):
    return tmp_path / "etc/dnf/libdnf5.conf.d/90-ci-mirrors.conf"


def downloads_end_in(tmp_path):
    return int((tmp_path / "run/ci-install/deadline").read_text()) - time.time()


def written_by(function, manager):
    """The text the script's `strict` or `patient` prints for a package manager."""
    body = re.search(rf"^{function}\(\) \{{\n(.*?)^\}}", SCRIPT.read_text(), re.MULTILINE | re.DOTALL)[1]
    branch = re.search(rf"^        {manager}\)(.*?);;$", body, re.MULTILINE | re.DOTALL)
    return "".join(re.findall(r"'([^']*)'", branch[1])) if branch else ""


def test_it_downloads_and_then_installs_with_the_settings(run, tmp_path):
    done, calls = run()
    assert done.returncode == 0, done.stderr
    install = "install -y --setopt=install_weak_deps=False"
    assert calls == [f"{install} --downloadonly a b", f"{install} a b"]
    assert "minrate=200k\n" in settings(tmp_path).read_text()


def test_it_takes_slow_mirrors_when_there_is_no_faster_one(run, tmp_path):
    """Two attempts with the settings fail, the third is without `minrate` and `timeout`."""
    done, calls = run(f"if grep -q minrate {settings(tmp_path)}; then echo '{SLOW}'; exit 1; fi")
    assert done.returncode == 0, done.stderr
    assert [call.split()[0] for call in calls] == ["install", "clean"] * 2 + ["install", "install"]
    assert settings(tmp_path).read_text() == "[main]\nmax_parallel_downloads=10\n"
    assert "no mirror is fast enough" in done.stdout


def test_it_keeps_what_an_earlier_call_settled_on(run, tmp_path):
    settings(tmp_path).parent.mkdir(parents=True)
    settings(tmp_path).write_text("[main]\n")
    done, _ = run()
    assert done.returncode == 0, done.stderr
    assert settings(tmp_path).read_text() == "[main]\n"


def test_it_fails_in_time_and_names_the_mirrors(run):
    start = time.monotonic()
    done, calls = run(f"echo '{SLOW}'; exec sleep 50", DOWNLOAD_SECONDS=2)
    assert done.returncode == 1
    assert time.monotonic() - start < 20
    assert "stopped after" in done.stderr and "could not be downloaded in" in done.stderr
    assert done.stderr.rstrip().endswith("slow.example")
    assert len(calls) == 1


@pytest.mark.parametrize("left, calls", [(-5, 0), (2, 1)])
def test_the_end_an_earlier_step_has_set_counts(run, tmp_path, left, calls):
    (tmp_path / "run/ci-install").mkdir(parents=True)
    (tmp_path / "run/ci-install/deadline").write_text(f"{int(time.time()) + left}\n")
    done, called = run("exec sleep 50")
    assert done.returncode == 1
    assert "could not be downloaded in" in done.stderr
    assert len(called) == calls


def test_a_job_that_outlives_that_end_had_a_longer_limit(run, tmp_path):
    (tmp_path / "run/ci-install").mkdir(parents=True)
    (tmp_path / "run/ci-install/deadline").write_text(f"{int(time.time()) - 400}\n")
    done, _ = run()
    assert done.returncode == 0, done.stderr
    assert 1400 < downloads_end_in(tmp_path) <= 1500


@pytest.mark.parametrize(
    "minutes, seconds", [("", 1500), ("30", 1500), ("60", 3300), ("10", 450), ("4", 180), ("x", 1500)]
)
def test_the_downloads_end_before_the_job_does(run, tmp_path, minutes, seconds):
    """Otherwise the job is cancelled without the message. Placing the command starts the clock."""
    done, calls = run(args=["--place", tmp_path / "run/ci-install"], JOB_MINUTES=minutes)
    assert done.returncode == 0, done.stderr
    assert calls == []
    assert seconds - 20 < downloads_end_in(tmp_path) <= seconds


def test_the_first_attempts_leave_most_of_the_time_to_the_last():
    attempt = int(re.search(r"CI_ATTEMPT_SECONDS:-(\d+)", SCRIPT.read_text())[1])
    assert 2 * attempt <= 1500 / 5


def test_the_placed_command_installs(run, tmp_path):
    """What the calls of the job share is beside it; a second placing keeps the end of the downloads."""
    place = tmp_path / "temp/ci-install"
    run(args=["--place", place], JOB_MINUTES=10)
    deadline = (place / "deadline").read_text()
    run(args=["--place", place], JOB_MINUTES=60)
    command = place / "bin/ci-install"
    assert command.stat().st_mode & 0o111 == 0o111
    assert command.read_text() == SCRIPT.read_text()
    done, calls = run(script=command, manager="apt")
    assert done.returncode == 0, done.stderr
    assert calls[-1].endswith(" a b")
    assert (place / "deadline").read_text() == deadline
    assert not (tmp_path / "run").exists() and not (tmp_path / "etc/apt/ci-mirrors.txt").exists()


def test_nothing_to_install_is_a_mistake(run):
    done, calls = run(args=[])
    assert (done.returncode, calls) == (2, [])
    assert "usage" in done.stderr


def test_an_unknown_system_is_said(run):
    done, _ = run(manager="")
    assert done.returncode == 1
    assert "found none of dnf" in done.stderr


@pytest.mark.parametrize("sudo", [True, False])
def test_it_becomes_root_or_says_that_it_cannot(tmp_path, sudo):
    for tool in ("sh", "env", "date"):
        (tmp_path / tool).symlink_to(shutil.which(tool))
    (tmp_path / "id").write_text("#!/bin/sh\necho 1000\n")
    (tmp_path / "id").chmod(0o755)
    if sudo:
        (tmp_path / "sudo").write_text('#!/bin/sh\nprintf "%s\\n" "$@"\n')
        (tmp_path / "sudo").chmod(0o755)
    env = {"PATH": str(tmp_path), "CI_JOB_MINUTES": "45", "CI_MISSING_INDEX": "accept"}
    done = subprocess.run(
        [tmp_path / "sh", SCRIPT, "a", "b*"], check=False, env=env, capture_output=True, text=True
    )
    if not sudo:
        assert done.returncode == 1 and "cannot install a b*: needs root or sudo" in done.stderr
        return
    words = done.stdout.splitlines()
    assert words[:2] == ["-n", "env"] and words[-4:] == ["sh", str(SCRIPT), "a", "b*"]
    assert {"CI_JOB_MINUTES=45", "CI_MISSING_INDEX=accept"} < set(words)
    # Every setting the script reads, but those of its tests.
    read = set(re.findall(r"\$\{(CI_\w+):-", SCRIPT.read_text())) - {"CI_INSTALL_ROOT", "CI_PAUSE_SECONDS"}
    assert {word.split("=")[0] for word in words[2:-4]} == read


def test_a_failure_without_a_reason_takes_four_attempts(run):
    done, calls = run("exit 1")
    assert done.returncode == 1
    assert "dnf failed with status 1" in done.stderr
    assert sum("--downloadonly" in call for call in calls) == 4
    assert calls.count("clean metadata") == 3


@pytest.mark.parametrize(
    "manager, install", [("dnf", "exec sleep 50"), *((manager, "exit 3") for manager in DOWNLOADS)]
)
def test_a_failed_installation_fails(run, install, manager):
    """With the package manager's own status, or 1 where it was stopped."""
    done, _ = run(install=install, manager=manager, INSTALL_SECONDS=1)
    assert done.returncode == (3 if install == "exit 3" else 1)
    assert "downloaded but could not be installed" in done.stderr


@pytest.mark.parametrize("left, seconds", [(1400, 1580), (5, 185)])
def test_an_installation_may_last_until_shortly_before_the_job_ends(run, tmp_path, left, seconds):
    run()
    (tmp_path / "bin/timeout").unlink()
    (tmp_path / "bin/timeout").write_text(f'#!/bin/sh\necho "$3" >>{tmp_path}/limits\n')
    (tmp_path / "bin/timeout").chmod(0o755)
    (tmp_path / "run/ci-install/deadline").write_text(f"{int(time.time()) + left}\n")
    done, _ = run()
    assert done.returncode == 0, done.stderr
    limit = int((tmp_path / "limits").read_text().splitlines()[-1])
    assert seconds - 20 < limit <= seconds


@pytest.mark.parametrize(
    "manager, expected",
    [
        (
            "apk",
            [
                (
                    "--cache-dir /var/cache/apk --cache-packages --cache-max-age 0 "
                    "cache download --add-dependencies a b"
                ),
                "--cache-dir /var/cache/apk --cache-packages add a b",
            ],
        ),
        ("pacman", ["-Syuw --noconfirm --needed a b", "-Su --noconfirm --needed a b"]),
        (
            "zypper",
            [
                "--non-interactive install --no-recommends --download-only -- a b",
                "--non-interactive --no-refresh install --no-recommends -- a b",
            ],
        ),
        ("xbps", ["-SDy a b", "-y a b"]),
        (
            "apt",
            [
                "-c CONF update -oAPT::Update::Error-Mode=any",
                "-c CONF install -y --no-install-recommends --download-only -o Dir::Cache::archives=CACHE a b",
                "-c CONF install -y --no-install-recommends -o Dir::Cache::archives=CACHE a b",
            ],
        ),
    ],
)
def test_the_others_download_and_then_install_too(run, tmp_path, manager, expected):
    done, calls = run(manager=manager)
    assert done.returncode == 0, done.stderr
    paths = {
        "CACHE": f"{tmp_path}/var/cache/apt/archives",
        "CONF": f"{tmp_path}/run/ci-install/apt.conf",
    }
    assert calls == [re.sub("CACHE|CONF", lambda name: paths[name[0]], call) for call in expected]


def test_an_image_that_empties_apts_directory_gets_another_one(run, tmp_path):
    """Debian's and Ubuntu's images do that at each update, and keep no packages after it."""
    clean = tmp_path / "etc/apt/apt.conf.d/docker-clean"
    clean.parent.mkdir(parents=True)
    clean.touch()
    done, calls = run(manager="apt")
    assert done.returncode == 0, done.stderr
    assert all(f"archives={tmp_path}/var/cache/ci-archives " in call for call in calls[1:])
    assert not (tmp_path / "var/cache/ci-archives").exists()


@pytest.mark.parametrize("image", [*IMAGES, *SPECIAL])
def test_without_a_failure_the_sources_stay_as_they_are(run, tmp_path, image):
    manager, path, text, _ = {**IMAGES, **SPECIAL}[image]
    done, _ = run(manager=manager, image=image)
    assert done.returncode == 0, done.stderr
    assert (tmp_path / path).read_text() == text
    changed = [str(file.relative_to(tmp_path)) for file in (tmp_path / "etc").rglob("*") if file.is_file()]
    own = {"apk": "etc/apk/config", "zypper": "etc/zypp/zypp.conf.d/90-ci-mirrors.conf"}
    assert set(changed) <= {path, own.get(manager, path)}


# What each package manager says of a package that does not exist, and of an index that did not arrive.
ABSENT = {
    "dnf": ("No match for argument: a", 1, "Failed to download metadata (metalink: ...) for repository"),
    "apk": ("  a (no such package):", 1, "WARNING: updating and opening https://x/main: timed out"),
    "pacman": ("error: target not found: a", 1, "error: failed to synchronize all databases"),
    "zypper": ("No provider of 'a' found.", 104, "Warning: Skipping repository 'x' because of the above"),
    "xbps": (
        "Package 'a' not found in repository pool.",
        2,
        "ERROR: [reposync] failed to fetch file `https://x/x86_64-repodata': Operation timed out",
    ),
    "apt": ("E: Unable to locate package a", 100, "W: Failed to fetch http://x/InRelease  Could not connect"),
}


@pytest.mark.parametrize("manager", ABSENT)
def test_a_package_that_does_not_exist_fails_at_once(run, manager):
    said, status, _ = ABSENT[manager]
    done, calls = run(f'echo "{said}"; exit {status}', manager=manager, PAUSE_SECONDS=30)
    assert done.returncode == status
    assert said in done.stderr and "that does not exist here" in done.stderr
    assert len(calls) == (2 if manager == "apt" else 1)


@pytest.mark.parametrize("manager", ABSENT)
def test_a_package_is_looked_for_again_when_an_index_did_not_arrive(run, tmp_path, manager):
    said, status, trouble = ABSENT[manager]
    (tmp_path / "said").write_text(f"{trouble}\n{said}\n")
    again = tmp_path / "again"
    done, _ = run(f"[ -e {again} ] || {{ : >{again}; cat {tmp_path}/said; exit {status}; }}", manager=manager)
    assert done.returncode == 0, done.stderr


@pytest.mark.parametrize(
    "said",
    [
        "E: Package 'a' has no installation candidate",
        "E: Version '9' for 'a' was not found",
        "E: Couldn't find any package by glob 'a*'",
    ],
)
def test_apt_has_other_words_for_it(run, said):
    done, calls = run(f'echo "{said}"; exit 100', manager="apt", PAUSE_SECONDS=30)
    assert (done.returncode, len(calls)) == (100, 2)


ACTION = ROOT / "actions/install-packages/action.yml"


def act(tmp_path, packages="", path="", **env):
    """Run the action's step as a user without root and without sudo."""
    step = ACTION.read_text(encoding="utf-8").split("      run: | # zizmor: ignore[github-env]\n")[1]
    (tmp_path / "step.sh").write_text(re.sub("^ {8}", "", step, flags=re.MULTILINE))
    programs = tmp_path / "bin"
    if not programs.exists():
        programs.mkdir()
        for tool in TOOLS:
            (programs / tool).symlink_to(shutil.which(tool))
        (programs / "id").unlink()
        (programs / "id").write_text("#!/bin/sh\necho 1000\n")
        (programs / "id").chmod(0o755)
    env = {
        "PATH": f"{programs}{path}",
        "PACKAGES": packages,
        "GITHUB_ACTION_PATH": str(ACTION.parent),
        "RUNNER_TEMP": str(tmp_path / "temp"),
        "GITHUB_PATH": str(tmp_path / "path"),
        **env,
    }
    return subprocess.run(
        [programs / "sh", "-e", tmp_path / "step.sh"], check=False, env=env, capture_output=True, text=True
    )


def test_the_action_without_packages_needs_neither_root_nor_sudo(tmp_path):
    (tmp_path / "temp").mkdir()
    (tmp_path / "path").touch()
    done = act(tmp_path)
    assert (done.returncode, done.stdout, done.stderr) == (0, "", "")
    place = tmp_path / "temp/ci-install"
    assert (tmp_path / "path").read_text() == f"{place}/bin\n"
    assert (place / "bin/ci-install").exists()
    act(tmp_path, path=f":{place}/bin")
    assert (tmp_path / "path").read_text() == f"{place}/bin\n"
    done = act(tmp_path, packages="a\n b* ")
    assert done.returncode == 1
    assert "cannot install a b*: needs root or sudo" in done.stderr


def test_in_a_container_the_entry_has_the_whole_path(tmp_path):
    """The runner knows only the PATH an image names; openSUSE's names none."""
    temp = tmp_path / "__w/_temp"
    temp.mkdir(parents=True)
    (tmp_path / "path").touch()
    assert act(tmp_path, RUNNER_TEMP=str(temp)).returncode == 0
    assert (tmp_path / "path").read_text() == f"{temp}/ci-install/bin:{tmp_path}/bin\n"


def test_the_action_only_warns_where_it_cannot_leave_the_command(tmp_path):
    done = act(tmp_path)
    assert done.returncode == 0
    assert done.stdout.startswith("::warning::") and done.stderr == ""
    assert act(tmp_path, packages="a").returncode == 1


@pytest.mark.parametrize("image", IMAGES)
def test_a_slow_mirror_is_stopped_and_the_next_one_used(run, tmp_path, image):
    """The first attempt hangs; for zypper, which leaves a slow mirror itself, it fails."""
    manager, path, _, second = IMAGES[image]
    first = "exit 1" if manager == "zypper" else "exec sleep 50"
    start = time.monotonic()
    done, _ = run(
        f"if [ ! -e {tmp_path}/again ]; then : >{tmp_path}/again; {first}; fi",
        manager=manager,
        image=image,
        ATTEMPT_SECONDS=1,
    )
    assert done.returncode == 0, done.stderr
    assert time.monotonic() - start < 20
    assert (tmp_path / path).read_text() == second
    reason = "zypper failed with status 1" if manager == "zypper" else "stopped after 1 seconds"
    assert done.stdout.splitlines()[-1] == f"{ABANDONED[image]}  {reason}"
    if manager == "apt":
        lines = (tmp_path / "etc/apt/ci-mirrors.txt").read_text().splitlines()
        assert [line.split("\t")[1] for line in lines] == ["priority:1", "priority:2", "priority:3"]
        assert lines[2].startswith(f"{ABANDONED[image]}\t")


def test_the_mirrors_of_the_runner_are_its_own(run, tmp_path):
    """GitHub's runners have a list of mirrors already, the nearest first."""
    listed = tmp_path / "etc/apt/its.txt"
    listed.parent.mkdir(parents=True)
    listed.write_text("http://near.example/ubuntu/\nhttps://far.example/ubuntu/\tpriority:7\n")
    again = tmp_path / "again"
    done, _ = run(f"[ -e {again} ] || {{ : >{again}; exit 1; }}", manager="apt", image="runner")
    assert done.returncode == 0, done.stderr
    assert (
        listed.read_text()
        == "https://far.example/ubuntu/\tpriority:1\nhttp://near.example/ubuntu/\tpriority:2\n"
    )
    assert done.stdout.splitlines()[-1] == "http://near.example/ubuntu/  apt-get failed with status 1"
    assert not (tmp_path / "etc/apt/ci-mirrors.txt").exists()


def test_sources_it_does_not_know_stay_as_they_are(run, tmp_path):
    done, calls = run("exit 1", manager="apt", image="another")
    assert done.returncode == 1
    assert len([call for call in calls if "update" in call]) == 4
    assert (tmp_path / "etc/apt/sources.list").read_text() == SPECIAL["another"][2]
    assert not (tmp_path / "etc/apt/ci-mirrors.txt").exists()
    assert "the image's own sources  apt-get failed with status 1" in done.stderr


def test_chimera_has_only_one_mirror_and_is_asked_again(run, tmp_path):
    done, calls = run("exit 1", manager="apk", image="chimera")
    assert done.returncode == 1
    assert len(calls) == 4
    written = (tmp_path / "etc/apk/repositories.d/00-ci-mirror.list").read_text()
    assert written == "set CHIMERA_REPO_URL=https://repo.chimera-linux.org\n"
    assert done.stderr.count("https://repo.chimera-linux.org  apk failed with status 1\n") == 4


@pytest.mark.parametrize("manager", ["apk", "zypper"])
def test_the_others_take_a_slow_mirror_when_there_is_no_faster_one(run, tmp_path, manager):
    """The third attempt may last longer than the first two, with the package manager's own settings."""
    count = f"{tmp_path}/count"
    done, _ = run(
        f"echo >>{count}; grep -c '' {count} >{count}.n; exec sleep 3", manager=manager, ATTEMPT_SECONDS=1
    )
    assert done.returncode == 0, done.stderr
    attempts = (tmp_path / "count.n").read_text().strip()
    assert attempts == ("1" if manager == "zypper" else "3")
    if manager != "zypper":
        assert "no mirror is fast enough" in done.stdout


@pytest.mark.parametrize("manager", ["apk", "pacman"])
def test_after_a_call_that_found_no_fast_mirror_the_first_attempt_is_not_cut_short(run, tmp_path, manager):
    settled = {"apk": "etc/apk/config", "pacman": "run/ci-install/settled"}[manager]
    (tmp_path / settled).parent.mkdir(parents=True)
    (tmp_path / settled).write_text("")
    (tmp_path / "run/ci-install").mkdir(parents=True, exist_ok=True)
    (tmp_path / "run/ci-install/mirrors").write_text("http://only.example\n")
    done, calls = run("exec sleep 3", manager=manager, ATTEMPT_SECONDS=1)
    assert done.returncode == 0, done.stderr
    assert len(calls) == 2


@pytest.mark.parametrize("manager", OTHERS)
def test_without_a_working_mirror_it_fails_and_names_each(run, manager):
    done, _ = run("exit 1", manager=manager)
    assert done.returncode == 1
    assert "could not be downloaded in 4 attempts" in done.stderr
    named = done.stderr.split("by mirror:\n")[1].splitlines()
    assert len(named) == 4 and len({line.split()[0] for line in named}) == 3
    assert all(line.endswith(" failed with status 1") for line in named)


def test_the_others_end_in_time_too(run):
    start = time.monotonic()
    done, _ = run("exec sleep 50", manager="apk", DOWNLOAD_SECONDS=4, ATTEMPT_SECONDS=1)
    assert done.returncode == 1
    assert time.monotonic() - start < 20
    assert "could not be downloaded in" in done.stderr


def test_an_index_that_does_not_arrive_fails_the_attempt(run):
    """apt-get update alone would only warn and go on with what it had."""
    done, calls = run(manager="apt", update="exit 100")
    assert done.returncode == 100
    assert len(calls) == 4 and all(call.endswith(" update -oAPT::Update::Error-Mode=any") for call in calls)


def test_a_caller_may_accept_a_missing_index_as_before(run):
    done, calls = run(manager="apt", MISSING_INDEX="accept")
    assert done.returncode == 0, done.stderr
    assert calls[0].endswith(" update")


def test_the_settings_leave_a_slow_mirror_and_then_take_one():
    """Options of dnf5.conf(5); minrate for `timeout` seconds ends a download, 1000 bytes is dnf's own."""
    assert written_by("strict", "dnf") == r"[main]\nminrate=200k\ntimeout=10\nmax_parallel_downloads=10\n"
    assert written_by("patient", "dnf") == r"[main]\nmax_parallel_downloads=10\n"


@pytest.mark.parametrize(
    "manager, settings",
    [
        # zypp.conf(5): bytes a second, and for how many seconds.
        (
            "zypper",
            (
                r"[main]\ndownload.min_download_speed = 204800\ndownload.min_download_speed_time = 10\n"
                r"download.connect_timeout = 10\n"
            ),
        ),
        # apt-transport-http(1) and apt.conf(5). Dl-Limit there is a maximum.
        ("apt", r'Acquire::http::Timeout "10";\nAcquire::https::Timeout "10";\n'),
        ("apk", "timeout 10"),  # apk(8)
    ],
)
def test_the_others_leave_a_silent_mirror_and_then_wait_as_they_always_did(manager, settings):
    assert written_by("strict", manager) == settings
    assert written_by("patient", manager) in (
        "",
        r"[main]\n",
        r'Acquire::Retries "0";\n',
    )


# A package manager that is told to fetch something, whatever options come first.
INSTALLING = re.compile(
    r"\b(?:(?:dnf5?|microdnf|yum|apt|apt-get|aptitude|zypper|apk)\s(?:[^|;&]*\s)?"
    r"(?:install|in|add|update|upgrade|dup|dist-upgrade|refresh|ref|download|fetch)\b"
    r"|pacman\s[^|;&]*-S|xbps-install\s+[^\s;])"
)
CPP = ROOT / ".github/workflows/cpp.yml"
DEFAULT = re.compile(r"inputs\.bootstrap == '([^']*)'")


def shared_files() -> list[Path]:
    """What callers run; this repository's own selftests may install as they like."""
    found = [path for path in (ROOT / ".github/workflows").glob("*.yml") if path.name != "ci.yml"]
    found = [path for path in found if not path.name.startswith("selftest-")]
    return [*found, *(ROOT / "actions").rglob("action.yml"), *(ROOT / "scripts").glob("*.sh")]


def commands(path: Path) -> list[str]:
    """The lines without comments and prose, a continued one as one."""
    text = re.sub(r"\\\n\s*", "", path.read_text(encoding="utf-8"))
    text = re.sub(r"^( *)description: .*\n(?:\1 +.*\n)*", "", text, flags=re.MULTILINE)
    text = DEFAULT.sub("", text)
    return [line for line in text.splitlines() if not line.lstrip().startswith(("#", "echo "))]


def test_every_installation_of_the_shared_workflows_goes_through_the_script():
    found = {
        path.relative_to(ROOT).as_posix(): [line for line in commands(path) if INSTALLING.search(line)]
        for path in shared_files()
    }
    found = {name: lines for name, lines in found.items() if lines}
    # The default of `bootstrap` is never run as it stands: see the next test.
    assert found.pop(".github/workflows/cpp.yml") == [
        "          apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y"
    ]
    assert set(found) == {"scripts/ci_install.sh"}
    for line in found["scripts/ci_install.sh"]:
        assert re.search(r'\blimited "\$limit" |\bset -- ', line), line


@pytest.mark.parametrize(
    "line",
    [
        "apk add --no-cache git",
        "apt-get update -qq && true",
        "sudo apt-get install -y git",
        "pacman -Syu --noconfirm git",
        "zypper --non-interactive install git",
        "xbps-install -Syu",
        "dnf -y install git",
    ],
)
def test_an_installation_is_recognized(line):
    assert INSTALLING.search(line)


def test_the_default_bootstrap_installs_the_same_packages_through_the_script():
    text = CPP.read_text(encoding="utf-8")
    default = " ".join(inputs(CPP)["bootstrap"]["default"].removeprefix(">-").split())
    assert DEFAULT.findall(text) == [default]
    packages = default.split("--no-install-recommends ")[1]
    assert f"&& 'CI_MISSING_INDEX=accept ci-install {packages}' || inputs.bootstrap" in text
    assert text.count("env: &bootstrap\n") == 1 and text.count("env: *bootstrap\n") == 3
    assert text.count('run: sh -ec "$BOOTSTRAP"\n') == 4


def test_every_job_has_the_command_before_its_bootstrap_and_knows_its_limit():
    text = CPP.read_text(encoding="utf-8")
    provide = (
        "      - name: Provide ci-install\n        uses: $/actions/install-packages\n        with:\n"
        "          timeout-minutes: ${{ inputs.timeout-minutes }}\n      - name: Bootstrap the container\n"
    )
    assert text.count(provide) == 4
    for name in ("cpp", "python", "node", "gradle"):
        text = (ROOT / f".github/workflows/{name}.yml").read_text(encoding="utf-8")
        setups = re.findall(r"uses: \$/actions/(?:job-env|\w+-setup)\n((?: {8,}.*\n)+)", text)
        assert len(setups) == 4, name
        assert all("timeout-minutes: ${{ inputs.timeout-minutes }}\n" in setup for setup in setups), name
