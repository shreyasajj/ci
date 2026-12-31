import json
from pathlib import Path

import pytest
from platform_targets import Leg, TargetError, outputs, parse_targets, result_name

FIXTURE = (Path(__file__).parent / "fixtures/change_plan/matrix.json").read_text("utf-8")
IMAGE = "x.invalid/i@sha256:" + "0" * 64
NAME = "ci-tests-integration-platform-{id}-integration"


def parse(*targets, **top):
    return parse_targets(json.dumps({"schema": 1, "targets": list(targets)} | top))


def test_reads_the_targets_in_their_order():
    targets = parse_targets(FIXTURE)
    assert list(targets)[:3] == ["fedora-45-kde", "ubuntu-24.04-sdk", "alpine-3.25"]
    fedora = targets["fedora-45-kde"]
    assert (fedora.platform, fedora.runs_on, fedora.interval_days) == ("Fedora 45 KDE", "ubuntu-latest", 1)
    assert fedora.tags == {"glibc", "systemd", "rpm"} and fedora.runnable
    assert targets["debian-arm64"].runs_on == "ubuntu-24.04-arm"


def test_a_minimal_target():
    target = parse({"id": "a", "name-of-another-tool": 1})["a"]
    assert (target.platform, target.image, target.tags, target.interval_days) == ("a", "", set(), None)
    assert target.runnable


def test_why_a_target_cannot_run():
    targets = parse_targets(FIXTURE)
    assert not targets["television"].runnable and targets["television"].blocked_by == "real-device-only"
    assert targets["neon"].blocked_by == "the owner has not allowed the image"
    assert targets["alpine-3.25"].blocked_by == ""
    assert not parse({"id": "a", "method": "not-available"})["a"].runnable


@pytest.mark.parametrize(
    ("target", "message"),
    [
        ("x", "is not an object"),
        ({}, "has no usable id"),
        ({"id": "a b"}, "has no usable id"),
        ({"id": "../a"}, "has no usable id"),
        ({"id": 5}, "has no usable id"),
        ({"id": "a", "image": "fedora:45"}, "pinned by digest"),
        ({"id": "a", "image": IMAGE + "\n"}, "pinned by digest"),
        ({"id": "a", "runs-on": ""}, "runs-on"),
        ({"id": "a", "runs-on": "a b"}, "runs-on"),
        ({"id": "a", "platform": 3}, "platform is not a text"),
        ({"id": "a", "blocker": ["x"]}, "blocker is not a text"),
        ({"id": "a", "tags": "glibc"}, "tags"),
        ({"id": "a", "tags": [1]}, "tags"),
        ({"id": "a", "interval_days": 0}, "interval_days"),
        ({"id": "a", "interval_days": True}, "interval_days"),
        ({"id": "a", "max_age_days": "7"}, "max_age_days"),
    ],
)
def test_refuses_a_wrong_target(target, message):
    with pytest.raises(TargetError, match=message):
        parse(target)


def test_refuses_a_wrong_file():
    with pytest.raises(TargetError, match="'a' more than once"):
        parse({"id": "a"}, {"id": "a"})
    with pytest.raises(TargetError, match="schema"):
        parse(schema=2)
    for text in ("[]", '{"schema": 1}', '{"schema": 1, "targets": {}}', '{"schema": 1, "targets": []}'):
        with pytest.raises(TargetError):
            parse_targets(text)


def test_result_name():
    assert result_name(NAME, "alpine-3.25") == "ci-tests-integration-platform-alpine-3.25-integration"
    for wrong in ("ci-tests-unit-x", "ci-tests-unit-{id}-{id}", "files-{id}", "ci-tests-unit-{id} x"):
        with pytest.raises(TargetError, match="result-name"):
            result_name(wrong, "a")


def test_outputs():
    targets = parse_targets(FIXTURE)
    legs = [
        Leg(targets["fedora-45-kde"], ("integrity", "x"), "class fetch"),
        Leg(targets["debian-arm64"], (), "r"),
    ]
    found = outputs(legs, NAME)
    assert json.loads(found["matrix"]) == {
        "include": [
            {
                "id": "fedora-45-kde",
                "platform": "Fedora 45 KDE",
                "image": "example.invalid/fedora-45-kde@sha256:" + "a" * 64,
                "runs-on": "ubuntu-latest",
                "method": "container-nested-kwin",
                "select": "integrity x",
                "reason": "class fetch",
            },
            {
                "id": "debian-arm64",
                "platform": "debian-arm64",
                "image": "example.invalid/debian-arm64@sha256:" + "a" * 64,
                "runs-on": "ubuntu-24.04-arm",
                "method": "container-nested-kwin",
                "select": "",
                "reason": "r",
            },
        ]
    }
    assert "\n" not in found["matrix"]
    assert found["legs"] == "2"
    assert found["required-results"].splitlines() == [
        "ci-tests-integration-platform-fedora-45-kde-integration",
        "ci-tests-integration-platform-debian-arm64-integration",
    ]
    assert outputs([], NAME) == {"matrix": '{"include":[]}', "legs": "0", "required-results": ""}
