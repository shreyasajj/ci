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
    *("sh", "cat", "chmod", "cp", "date", "grep", "id", "mkdir", "mktemp", "mv", "rm", "sed"),
    *("sleep", "sort", "tee", "timeout", "touch", "uniq"),
)
# A failure that is the fault of a mirror.
LOST = "echo 'Failed to fetch http://slow.example/a: Connection timed out'; exit 1"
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
LISTED = "mirror+file:PRIVATE/http"
# What the images have, and what the package manager gets with the second mirror first.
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
        f"URIs: {LISTED}/archive.ubuntu.com/ubuntu\nURIs: {LISTED}/security.ubuntu.com/ubuntu\n",
    ),
    "ubuntu-ports": (
        "apt",
        "etc/apt/sources.list.d/ubuntu.sources",
        "URIs: http://ports.ubuntu.com/ubuntu-ports/\n",
        f"URIs: {LISTED}/ports.ubuntu.com/ubuntu-ports\n",
    ),
    "ubuntu-22.04": (
        "apt",
        "etc/apt/sources.list",
        (
            "deb http://archive.ubuntu.com/ubuntu/ jammy main\n"
            "deb http://security.ubuntu.com/ubuntu/ jammy-security main\n"
        ),
        (
            f"deb {LISTED}/archive.ubuntu.com/ubuntu jammy main\n"
            f"deb {LISTED}/security.ubuntu.com/ubuntu jammy-security main\n"
        ),
    ),
    "debian": (
        "apt",
        "etc/apt/sources.list.d/debian.sources",
        "URIs: http://deb.debian.org/debian\nURIs: http://deb.debian.org/debian-security\n",
        f"URIs: {LISTED}/deb.debian.org/debian\nURIs: http://deb.debian.org/debian-security\n",
    ),
    "debian-11": (
        "apt",
        "etc/apt/sources.list",
        (
            "deb http://deb.debian.org/debian bullseye main\n"
            "deb http://deb.debian.org/debian-security bullseye-security main\n"
        ),
        (
            f"deb {LISTED}/deb.debian.org/debian bullseye main\n"
            "deb http://deb.debian.org/debian-security bullseye-security main\n"
        ),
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
PRIVATE = "run/ci-install/apt"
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
        path = {**IMAGES, **SPECIAL}[image or IMAGE_OF[manager]][1] if manager in IMAGE_OF else ""
        if manager:
            program = programs / PROGRAMS.get(manager, manager)
            program.write_text(
                f'#!/bin/sh\necho "$*" >>{tmp_path}/calls\n'
                # What it finds: its sources, the copy of them if it is given one, and its settings.
                f"for file in {tmp_path}/{path} {tmp_path}/{path.replace('etc/apt', PRIVATE)}; do\n"
                f"[ ! -f $file ] || cat $file >{tmp_path}/seen\ndone\n"
                f"[ ! -e {settings(tmp_path)} ] || cat {settings(tmp_path)} >{tmp_path}/settings\n"
                f'case "$*" in\n*clean*) ;;\n*update*) {update} ;;\n'
                f"{DOWNLOADS[manager]}) {download} ;;\n*) {install} ;;\nesac\n"
            )
            program.chmod(0o755)
        if manager and manager != "dnf":
            text = {**IMAGES, **SPECIAL}[image or IMAGE_OF[manager]][2]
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
    assert "minrate=200k\n" in (tmp_path / "settings").read_text()
    assert not settings(tmp_path).exists()


def test_it_takes_slow_mirrors_when_there_is_no_faster_one(run, tmp_path):
    """Two attempts with the settings fail, the third is without `minrate` and `timeout`."""
    done, calls = run(f"if grep -q minrate {settings(tmp_path)}; then echo '{SLOW}'; exit 1; fi")
    assert done.returncode == 0, done.stderr
    assert [call.split()[0] for call in calls] == ["install", "clean"] * 2 + ["install", "install"]
    assert (tmp_path / "settings").read_text() == "[main]\nmax_parallel_downloads=10\n"
    assert "no mirror is fast enough" in done.stdout


def test_it_keeps_what_an_earlier_call_settled_on_and_the_systems_own_file(run, tmp_path):
    settings(tmp_path).parent.mkdir(parents=True)
    settings(tmp_path).write_text("[main]\nkeep=this\n")
    (tmp_path / "run/ci-install").mkdir(parents=True)
    (tmp_path / "run/ci-install/settings").write_text("[main]\n")
    done, _ = run()
    assert done.returncode == 0, done.stderr
    assert (tmp_path / "settings").read_text() == "[main]\n"
    assert settings(tmp_path).read_text() == "[main]\nkeep=this\n"


def test_it_fails_in_time_and_names_the_mirrors(run):
    start = time.monotonic()
    done, calls = run(f"echo '{SLOW}'; exec sleep 50", DOWNLOAD_SECONDS=2)
    assert done.returncode == 1
    assert time.monotonic() - start < 20
    assert "stopped after" in done.stderr and "could not be downloaded in" in done.stderr
    assert done.stderr.rstrip().endswith("slow.example")
    assert len(calls) == 1


def limits(run, tmp_path, *, place=None, **env):
    """The seconds the download and the installation get."""
    if place is not None:
        run(args=["--place", tmp_path / "place"], **place)
    run()
    (tmp_path / "bin/timeout").unlink()
    (tmp_path / "bin/timeout").write_text(f'#!/bin/sh\necho "$3" >>{tmp_path}/limits\n')
    (tmp_path / "bin/timeout").chmod(0o755)
    (tmp_path / "limits").unlink(missing_ok=True)
    script = SCRIPT if place is None else tmp_path / "place/bin/ci-install"
    done, _ = run(script=script, **env)
    assert done.returncode == 0, done.stderr
    return [int(line) for line in (tmp_path / "limits").read_text().split()]


@pytest.mark.parametrize(
    "minutes, seconds",
    [
        # Downloads, and the installation, both counted from now on.
        ("30", (1500, 1680)),
        ("60", (3300, 3480)),
        ("10", (450, 540)),
        ("4", (180, 216)),
        ("1", (45, 54)),
        ("08", (360, 432)),
        ("10.5", (450, 540)),
        # Not known, or not a limit.
        *((minutes, (1500, 1680)) for minutes in ("", "0", "00", "x", "-5", "1e3", "999999999999", "5; id")),
    ],
)
@pytest.mark.parametrize("placed", [True, False])
def test_every_limit_is_inside_the_job(run, tmp_path, minutes, seconds, placed):
    """Otherwise the job is cancelled without the message."""
    env = {"JOB_MINUTES": minutes}
    found = limits(run, tmp_path, place=env) if placed else limits(run, tmp_path, **env)
    assert all(limit - 15 < got <= limit for got, limit in zip(found, seconds, strict=True)), found


@pytest.mark.parametrize(
    "ago, seconds",
    [
        (300, (225, 270)),  # the second half of a job of ten minutes
        (590, (8, 9)),
        (700, (450, 540)),  # that cannot be: as if it began now
        (-50, (450, 540)),
    ],
)
def test_the_job_began_before_its_first_installation(run, tmp_path, ago, seconds):
    began = int(time.time()) - ago
    found = limits(run, tmp_path, JOB_MINUTES=10, JOB_START=began)
    assert all(limit - 15 < got <= limit for got, limit in zip(found, seconds, strict=True)), found


def test_a_job_that_outlives_its_end_had_a_longer_limit(run, tmp_path):
    (tmp_path / "place/bin").mkdir(parents=True)
    shutil.copy(SCRIPT, tmp_path / "place/bin/ci-install")
    (tmp_path / "place/job-end").write_text(f"{int(time.time()) - 10}\n")
    done, _ = run(script=tmp_path / "place/bin/ci-install")
    assert done.returncode == 0, done.stderr


@pytest.mark.parametrize("text", ["$(touch evil)", "a[$(touch evil)]", "1 + 1", "", "\n\n"])
def test_the_end_of_the_job_is_only_a_number(run, tmp_path, text):
    """Any step of the job can write that file, and root reads it."""
    (tmp_path / "place/bin").mkdir(parents=True)
    shutil.copy(SCRIPT, tmp_path / "place/bin/ci-install")
    (tmp_path / "place/job-end").write_text(text)
    done, _ = run(script=tmp_path / "place/bin/ci-install")
    assert done.returncode == 0, done.stderr
    assert not Path("evil").exists()


def test_the_first_attempts_leave_most_of_the_time_to_the_last():
    attempt = int(re.search(r"attempt_seconds:=(\d+)", SCRIPT.read_text())[1])
    assert 2 * attempt <= 1500 / 5


def test_the_placed_command_installs(run, tmp_path):
    """A second placing that does not know the limit keeps what the first one has said."""
    place = tmp_path / "temp/ci-install"
    run(args=["--place", place], JOB_MINUTES=10)
    told = (place / "job-end").read_text()
    run(args=["--place", place])
    command = place / "bin/ci-install"
    assert command.stat().st_mode & 0o111 == 0o111
    assert command.read_text() == SCRIPT.read_text()
    done, calls = run(script=command, manager="apt")
    assert done.returncode == 0, done.stderr
    assert calls[-1].endswith(" a b")
    assert (place / "job-end").read_text() == told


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
    for tool in ("sh", "env", "date", "cat"):
        (tmp_path / tool).symlink_to(shutil.which(tool))
    (tmp_path / "id").write_text("#!/bin/sh\necho 1000\n")
    (tmp_path / "id").chmod(0o755)
    if sudo:
        (tmp_path / "sudo").write_text('#!/bin/sh\nprintf "%s\\0" "$@"\n')
        (tmp_path / "sudo").chmod(0o755)
    env = {"PATH": str(tmp_path), "CI_JOB_MINUTES": "45", "CI_MISSING_INDEX": "accept"}
    done = subprocess.run(
        [tmp_path / "sh", SCRIPT, "a", "b*"], check=False, env=env, capture_output=True, text=True
    )
    if not sudo:
        assert done.returncode == 1 and "cannot install a b*: needs root or sudo" in done.stderr
        return
    words = done.stdout.removesuffix("\0").split("\0")
    assert words[:2] == ["-n", "env"]
    # The text itself, as the file could be another one when root reads it.
    assert words[-6:] == ["sh", "-c", SCRIPT.read_text().rstrip("\n"), "ci-install", "a", "b*"]
    settings = dict(word.split("=") for word in words[2:-6])
    assert settings["CI_MISSING_INDEX"] == "accept"
    assert 2680 < int(settings["CI_JOB_END"]) - time.time() <= 2700
    # Every setting the script reads, but those of its tests.
    read = set(re.findall(r"\$\{(CI_\w+):-", SCRIPT.read_text())) - {"CI_INSTALL_ROOT", "CI_PAUSE_SECONDS"}
    assert set(settings) == read - {"CI_JOB_MINUTES", "CI_JOB_START"}


def test_a_failure_without_a_reason_takes_four_attempts(run):  # dnf asks for other mirrors itself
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
                "-c CONF update",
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
        "CONF": f"{tmp_path}/run/ci-install/settings",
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
    assert (tmp_path / "seen").read_text() == text
    left = [str(file.relative_to(tmp_path)) for file in (tmp_path / "etc").rglob("*") if file.is_file()]
    assert set(left) <= {path}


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


def once(tmp_path, command):
    """A download that does this the first time only."""
    return f"[ -e {tmp_path}/again ] || {{ : >{tmp_path}/again; {command}; }}"


def found(tmp_path):
    """The sources of the last call, with the directory of the copies named PRIVATE."""
    return (tmp_path / "seen").read_text().replace(f"{tmp_path}/{PRIVATE}", "PRIVATE")


@pytest.mark.parametrize("image", IMAGES)
def test_a_slow_mirror_is_stopped_and_the_next_one_used(run, tmp_path, image):
    """The first attempt hangs; for zypper, which leaves a slow mirror itself, it fails."""
    manager, path, text, second = IMAGES[image]
    start = time.monotonic()
    done, _ = run(
        once(tmp_path, LOST if manager == "zypper" else "exec sleep 50"),
        manager=manager,
        image=image,
        ATTEMPT_SECONDS=1,
    )
    assert done.returncode == 0, done.stderr
    assert time.monotonic() - start < 20
    assert found(tmp_path) == second
    reason = "zypper failed with status 1" if manager == "zypper" else r"stopped after \d+ seconds, too slow"
    assert re.fullmatch(f"{re.escape(ABANDONED[image])}  {reason}", done.stdout.splitlines()[-1])
    if manager == "apt":
        lines = next((tmp_path / PRIVATE / "http").rglob("ubuntu*")).read_text().splitlines()
        assert [line.split("\t")[1] for line in lines] == ["priority:1", "priority:2", "priority:3"]
        assert lines[2].startswith(f"{ABANDONED[image]}\t")
    # Nothing of it stays for the later steps, but the next call goes on there.
    left = [str(file.relative_to(tmp_path)) for file in (tmp_path / "etc").rglob("*") if file.is_file()]
    assert set(left) <= {path}
    assert (tmp_path / path).read_text() == text
    (tmp_path / "seen").unlink()
    done, _ = run(manager=manager, image=image)
    assert done.returncode == 0, done.stderr
    assert found(tmp_path) == second
    assert (tmp_path / path).read_text() == text


@pytest.mark.parametrize("image", IMAGES)
def test_after_a_failure_too_nothing_stays(run, tmp_path, image):
    manager, path, text, _ = IMAGES[image]
    done, _ = run(LOST, manager=manager, image=image)
    assert done.returncode == 1
    assert (tmp_path / path).read_text() == text


def test_the_commands_of_an_attempt_share_its_time(run):
    """An index that took most of it leaves the packages the rest, not as much again."""
    start = time.monotonic()
    done, _ = run(
        "exec sleep 50",
        manager="apt",
        update="sleep 5",
        ATTEMPT_SECONDS=6,
        DOWNLOAD_SECONDS=9,
    )
    assert done.returncode == 1
    assert int(re.search(r"stopped after (\d+) seconds, too slow", done.stderr)[1]) <= 4
    assert time.monotonic() - start < 25


def test_the_mirrors_of_the_runner_are_its_own(run, tmp_path):
    """GitHub's runners have a list of mirrors already, the nearest first."""
    listed = tmp_path / "etc/apt/its.txt"
    listed.parent.mkdir(parents=True)
    before = "http://near.example/ubuntu/\nhttps://far.example/ubuntu/\tpriority:7\n"
    listed.write_text(before)
    done, _ = run(once(tmp_path, LOST), manager="apt", image="runner")
    assert done.returncode == 0, done.stderr
    assert found(tmp_path) == "URIs: mirror+file:PRIVATE/etc/apt/its.txt\n"
    assert (
        tmp_path / PRIVATE / "etc/apt/its.txt"
    ).read_text() == "https://far.example/ubuntu/\tpriority:1\nhttp://near.example/ubuntu/\tpriority:2\n"
    assert done.stdout.splitlines()[-1] == "http://near.example/ubuntu/  apt-get failed with status 1"
    assert listed.read_text() == before


def test_the_indexes_get_the_names_of_the_systems_sources(run, tmp_path):
    """A later apt-get install without an update finds them. The names are apt's; the selftest has the real ones."""
    lists = tmp_path / "var/lib/apt/lists"
    lists.mkdir(parents=True)
    prefix = f"{tmp_path}/{PRIVATE}".replace("/", "_")
    (lists / f"{prefix}_http_archive.ubuntu.com_ubuntu_dists_noble_InRelease").touch()
    (lists / f"{prefix}_etc_apt_its.txt_dists_noble_InRelease").touch()
    (lists / "packages.example_dists_x_InRelease").touch()
    done, _ = run(manager="apt")
    assert done.returncode == 0, done.stderr
    assert sorted(file.name for file in lists.iterdir()) == [
        "_etc_apt_its.txt_dists_noble_InRelease",
        "archive.ubuntu.com_ubuntu_dists_noble_InRelease",
        "packages.example_dists_x_InRelease",
    ]


def test_sources_it_does_not_know_stay_as_they_are(run, tmp_path):
    done, calls = run(LOST, manager="apt", image="another")
    assert done.returncode == 1
    assert len([call for call in calls if "update" in call]) == 4
    assert found(tmp_path) == SPECIAL["another"][2]
    assert not (tmp_path / PRIVATE).exists()
    assert "the image's own sources  apt-get failed with status 1" in done.stderr


def test_chimera_has_only_one_mirror_and_is_asked_again(run, tmp_path):
    done, calls = run(LOST, manager="apk", image="chimera")
    assert done.returncode == 1
    assert len(calls) == 4
    assert not (tmp_path / "etc/apk/repositories.d/00-ci-mirror.list").exists()
    assert done.stderr.count("https://repo.chimera-linux.org  apk failed with status 1\n") == 4


@pytest.mark.parametrize(
    "said",
    [
        "E: Unable to correct problems, you have held broken packages.",
        "E: Could not get lock /var/lib/dpkg/lock-frontend. It is held by process 7 (apt-get)",
        "E: dpkg was interrupted, you must manually run 'sudo dpkg --configure -a' to correct the problem.",
    ],
)
def test_apt_fails_at_once_when_no_mirror_is_at_fault(run, tmp_path, said):
    """As apt-get alone did, and the next call still asks the system's own mirror."""
    (tmp_path / "said").write_text(said)
    done, calls = run(f"cat {tmp_path}/said; exit 100", manager="apt", PAUSE_SECONDS=30)
    assert (done.returncode, len(calls)) == (100, 2)
    assert "not the fault of a mirror" in done.stderr
    assert not (tmp_path / "run/ci-install/moved").exists()


@pytest.mark.parametrize("manager", ["apk", "pacman", "zypper", "xbps"])
def test_the_others_try_again_but_keep_the_mirror(run, tmp_path, manager):
    """What they say of each failure is not known that well."""
    done, calls = run("echo conflict; exit 3", manager=manager)
    assert done.returncode == 3
    assert len([call for call in calls if "clean" not in call]) == 4
    assert found(tmp_path) == IMAGES[IMAGE_OF[manager]][2]
    assert not (tmp_path / "run/ci-install/moved").exists()


@pytest.mark.parametrize("rate, attempts", [(900, 1), (100, 2)])
def test_a_download_that_goes_on_well_is_not_cut(run, tmp_path, rate, attempts):
    """Nine seconds of it, where an attempt has four before its speed counts."""
    network = tmp_path / "proc/net/dev"
    network.parent.mkdir(parents=True)
    head = "Inter-|   Receive\n face |bytes    packets\n    lo: 99999999999 1 0\n"
    (tmp_path / "head").write_text(head)
    count = (
        f"n=0; for i in 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15 16 17 18; do n=$((n + {rate} * 512)); "
        f'{{ cat {tmp_path}/head; echo "  eth0: $n 5 0"; }} >{network}.new; mv {network}.new {network}; '
        "sleep 0.5; done"
    )
    network.write_text(head)
    done, calls = run(once(tmp_path, count), manager="apk", ATTEMPT_SECONDS=4)
    assert done.returncode == 0, done.stderr
    assert len(calls) == attempts + 1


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
    settled = "run/ci-install/settings"
    (tmp_path / settled).parent.mkdir(parents=True)
    (tmp_path / settled).write_text("")
    (tmp_path / "run/ci-install/mirrors").write_text("http://only.example\n")
    done, calls = run("exec sleep 3", manager=manager, ATTEMPT_SECONDS=1)
    assert done.returncode == 0, done.stderr
    assert len(calls) == 2


@pytest.mark.parametrize("manager", OTHERS)
def test_without_a_working_mirror_it_fails_and_names_each(run, manager):
    done, _ = run(LOST, manager=manager)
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


PARTIAL = (
    "Err:3 http://security.ubuntu.com/ubuntu noble-security InRelease\n"
    "W: Failed to fetch http://security.ubuntu.com/ubuntu/dists/noble-security/InRelease  Connection timed out\n"
    "W: Some index files failed to download. They have been ignored, or old ones used instead.\n"
)


@pytest.mark.parametrize("accept", [True, False])
def test_an_index_that_arrives_from_the_next_mirror_is_not_missing(run, tmp_path, accept):
    """apt-get update alone only warns, and the job goes on without the security updates."""
    (tmp_path / "partial").write_text(PARTIAL)
    env = {"MISSING_INDEX": "accept"} if accept else {}
    done, calls = run(manager="apt", update=once(tmp_path, f"cat {tmp_path}/partial"), **env)
    assert done.returncode == 0, done.stderr
    assert sum(call.endswith("update") for call in calls) == 2
    assert "::warning::" not in done.stdout
    assert "archive.ubuntu.com/ubuntu  not every index arrived" in done.stdout


def test_an_index_that_never_arrives_is_named_or_an_error(run, tmp_path):
    (tmp_path / "partial").write_text(PARTIAL)
    done, calls = run(manager="apt", update=f"cat {tmp_path}/partial", MISSING_INDEX="accept")
    assert done.returncode == 0, done.stderr
    assert sum(call.endswith("update") for call in calls) == 3
    assert (
        "::warning::ci-install goes on without what it could not load: "
        "http://security.ubuntu.com/ubuntu/dists/noble-security/InRelease\n"
    ) in done.stdout
    done, calls = run(manager="apt", update=f"cat {tmp_path}/partial")
    assert done.returncode == 100
    assert len(calls) == 4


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
        ("apt", r'Acquire::http::Timeout "10";\nAcquire::https::Timeout "10";\nAcquire::Retries "0";\n'),
        ("apk", "timeout 10"),  # apk(8)
    ],
)
def test_the_others_leave_a_silent_mirror_and_then_wait_as_they_always_did(manager, settings):
    assert written_by("strict", manager) == settings
    assert written_by("patient", manager) in ("", r"[main]\n")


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
        assert re.search(r'\blimited "\$(limit|seconds)" |^ +apt "\$', line), line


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
