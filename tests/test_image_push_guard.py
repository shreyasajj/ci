"""scripts/image_push_guard.sh is a shell script: the action that runs it needs nothing but sh."""

import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).parent.parent / "scripts/image_push_guard.sh"
IMAGE = "ghcr.io/owner/name"


def run(event="push", ref="refs/heads/main", default="main", push="true", image=IMAGE):
    command = ["sh", str(SCRIPT), event, ref, default, push, image]
    return subprocess.run(command, check=False, capture_output=True, text=True, env={"PATH": "/usr/bin:/bin"})


@pytest.mark.parametrize("event", ["push", "schedule", "workflow_dispatch"])
def test_the_default_branch_may_push(event):
    result = run(event)
    assert (result.returncode, result.stdout) == (0, "push=true\n")


@pytest.mark.parametrize("event", ["pull_request", "pull_request_target", "merge_group", "workflow_run", ""])
def test_no_other_event_may_push(event):
    result = run(event)
    assert result.returncode == 1 and "::error::" in result.stdout and "push=" not in result.stdout


@pytest.mark.parametrize(
    ("ref", "default"),
    [
        ("refs/heads/feature", "main"),
        ("refs/heads/main2", "main"),
        ("refs/tags/main", "main"),
        ("refs/pull/3/merge", "main"),
        ("refs/heads/", ""),
        ("refs/heads/main", ""),
    ],
)
def test_no_other_ref_may_push(ref, default):
    result = run("workflow_dispatch", ref, default)
    assert result.returncode == 1 and "only the default branch" in result.stdout
    assert "push=" not in result.stdout


@pytest.mark.parametrize("event", ["pull_request", "push", "schedule"])
def test_without_a_push_every_run_builds(event):
    result = run(event, "refs/pull/3/merge", "main", "false")
    assert (result.returncode, result.stdout) == (0, "push=false\n")


@pytest.mark.parametrize("push", ["", "yes", "True", "1"])
def test_push_is_true_or_false(push):
    result = run(push=push)
    assert result.returncode == 1 and "push is true or false" in result.stdout


@pytest.mark.parametrize(
    "image",
    [
        "",
        "name",
        "owner/name",
        "ghcr.io/name",
        "GHCR.io/owner/name",
        "ghcr.io/owner/name:tag",
        "ghcr.io/owner/name@sha256:00",
        "ghcr.io/owner/name extra",
        "ghcr.io//name",
        "/ghcr.io/owner/name",
        "ghcr.io/owner/name/",
        "ghcr.io/owner/$(id)",
    ],
)
def test_the_image_is_a_plain_name(image):
    for push in ("true", "false"):
        result = run(push=push, image=image)
        assert result.returncode == 1 and "is not registry/owner/name" in result.stdout


def test_a_deeper_name_is_a_name():
    assert run(image="ghcr.io/owner/group/name").stdout == "push=true\n"
