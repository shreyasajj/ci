"""scripts/blackhole_containers.sh with stand-ins for the runner's tools; selftest-guards.yml runs it
for real."""

import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).parent.parent / "scripts/blackhole_containers.sh"
TOOLS = ("ip", "iptables", "systemctl")
# Answers as systemd-resolved does for a host without an address, unless a test sets LEAK or DEAF.
DIG = """
case "$*" in
  *localhost*) [ -n "${DEAF:-}" ] || echo 127.0.0.1 ;;
  *ghcr.io*) [ -z "${LEAK:-}" ] || echo 192.0.2.7 ;;
esac
exit "${DIG_STATUS:-0}"
"""


@pytest.fixture
def run(tmp_path):
    tools, root = tmp_path / "bin", tmp_path / "root"
    tools.mkdir()
    root.mkdir()
    log = tmp_path / "log"

    def tool(name, body=""):
        path = tools / name
        path.write_text(f'#!/bin/sh\necho "{name} $*" >> "{log}"\n{body}\n')
        path.chmod(0o755)

    for name in TOOLS:
        tool(name, '[ "$1" != "netns" ] || [ "$2" != "exec" ] || { shift 3; exec "$@"; }')
    tool("dig", DIG)
    tool("sudo", 'exec "$@"')
    tool("uname", "echo Linux")
    tool("id", "echo 1001")

    def start(hosts="\narchive.neon.kde.org\n  ghcr.io \n", broken="", **env):
        if broken:
            tool(broken, "exit 1")
        env = {"PATH": f"{tools}:/usr/bin:/bin"} | env
        command = ["sh", str(SCRIPT), hosts, str(root)]
        result = subprocess.run(command, check=False, capture_output=True, text=True, env=env)
        return result, log.read_text().splitlines() if log.exists() else []

    start.root, start.tool = root, tool
    return start


def test_sends_every_dns_query_to_the_runners_resolver(run):
    result, log = run()
    assert result.returncode == 0, result.stdout + result.stderr
    settings = (run.root / "run/systemd/resolved.conf.d/blackhole-hosts.conf").read_text()
    assert settings == "[Resolve]\nReadEtcHosts=yes\nDNSStubListenerExtra=192.0.2.53\n"
    rules = [line for line in log if line.startswith("iptables ")]
    for chain in ("PREROUTING", "OUTPUT"):
        for protocol in ("udp", "tcp"):
            assert [r for r in rules if f"-I {chain} " in r and f"-p {protocol} --dport 53" in r], rules
    assert all("! --uid-owner systemd-resolve" in rule for rule in rules if "OUTPUT" in rule)
    assert log.index("systemctl restart systemd-resolved") < log.index(rules[0])
    assert log[-1] == "ip netns delete blackhole"
    assert result.stdout.splitlines() == [
        "Not reachable from docker build (BuildKit, legacy builder, buildx): archive.neon.kde.org ghcr.io",
        "Not reachable from containers (docker run, docker compose, services): archive.neon.kde.org ghcr.io",
    ]


@pytest.mark.parametrize(
    ("env", "message"),
    [
        ({"LEAK": "1"}, "still gets an address of ghcr.io"),
        ({"DEAF": "1"}, "are not intercepted"),
        ({"DIG_STATUS": "9"}, "no answer about archive.neon.kde.org"),
        ({"broken": "iptables"}, "cannot cut off"),
        ({"broken": "systemctl"}, "cannot cut off"),
        ({"broken": "dig"}, "are not intercepted"),
        ({"broken": "ip"}, "cannot cut off"),
    ],
)
def test_fails_when_the_hosts_are_not_cut_off(run, env, message):
    result, _ = run(**env)
    assert result.returncode != 0
    assert result.stdout.count("::error::") == 1 and message in result.stdout
    assert "Not reachable" not in result.stdout


def test_a_job_container_covers_itself_only(run):
    (run.root / ".dockerenv").touch()
    result, log = run()
    assert result.returncode == 0 and log == []
    assert result.stdout.startswith("Not covered: containers that this job's own container starts")


def test_a_runner_without_linux_has_nothing_to_cover(run):
    run.tool("uname", "echo Darwin")
    result, log = run()
    assert result.returncode == 0 and log == ["uname -s"]
    assert result.stdout.startswith("Not covered:")


def test_root_needs_no_sudo(run):
    run.tool("id", "echo 0")
    run.tool("sudo", "exit 1")
    result, _ = run()
    assert result.returncode == 0, result.stdout + result.stderr
