"""scripts/blackhole_hosts.sh is a shell script, because it runs before a container has Python."""

import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).parent.parent / "scripts/blackhole_hosts.sh"


def run(file, hosts, event="workflow_dispatch", **env):
    command = ["sh", str(SCRIPT), event, hosts, str(file)]
    env = {"PATH": "/usr/bin:/bin"} | env
    return subprocess.run(command, check=False, capture_output=True, text=True, env=env)


@pytest.fixture
def hosts_file(tmp_path):
    path = tmp_path / "hosts"
    path.write_text("127.0.0.1 localhost\n")
    return path


@pytest.mark.parametrize("event", ["workflow_dispatch", "schedule"])
def test_adds_every_host_for_both_address_families(hosts_file, event):
    result = run(hosts_file, "\narchive.neon.kde.org\n  ghcr.io \n", event)
    assert result.returncode == 0, result.stdout
    assert hosts_file.read_text() == (
        "127.0.0.1 localhost\n"
        "0.0.0.0 archive.neon.kde.org\n:: archive.neon.kde.org\n0.0.0.0 ghcr.io\n:: ghcr.io\n"
    )
    assert "archive.neon.kde.org ghcr.io" in result.stdout


@pytest.mark.parametrize("event", ["pull_request", "push", "merge_group", "pull_request_target", ""])
def test_refused_where_the_result_counts(hosts_file, event):
    result = run(hosts_file, "ghcr.io", event)
    assert result.returncode == 1 and "::error::" in result.stdout
    assert hosts_file.read_text() == "127.0.0.1 localhost\n"


@pytest.mark.parametrize(
    "host",
    [
        "localhost",
        "https://ghcr.io",
        "ghcr.io/x",
        "*.ghcr.io",
        ".ghcr.io",
        "ghcr.io.",
        "-a.b",
        "a..b",
        "a.b;c",
        "\n",
    ],
)
def test_refuses_what_is_no_host(hosts_file, host):
    result = run(hosts_file, f"ghcr.io\n{host}" if host.strip() else host)
    assert result.returncode == 1 and "::error::" in result.stdout
    assert hosts_file.read_text() == "127.0.0.1 localhost\n"


def test_uses_sudo_on_the_runner(hosts_file, tmp_path):
    hosts_file.chmod(0o444)
    sudo = tmp_path / "bin/sudo"
    sudo.parent.mkdir()
    sudo.write_text(f'#!/bin/sh\nchmod u+w "{hosts_file}"\nexec "$@"\n')
    sudo.chmod(0o755)
    result = run(hosts_file, "ghcr.io", PATH=f"{sudo.parent}:/usr/bin:/bin")
    assert result.returncode == 0, result.stderr
    assert hosts_file.read_text().endswith("0.0.0.0 ghcr.io\n:: ghcr.io\n")


def test_fails_when_it_cannot_write(tmp_path):
    result = run(tmp_path / "missing/hosts", "ghcr.io", PATH="/bin")
    assert result.returncode != 0
