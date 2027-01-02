import io
import json
import runpy
import sys
import urllib.error

import pytest
import resolve_image
from resolve_image import main, resolve

DIGEST = "sha256:" + "a" * 64
IMAGE = f"ghcr.io/owner/sdk@{DIGEST}"
FALLBACK = "ubuntu:24.04@sha256:" + "b" * 64
MANIFEST = f"https://ghcr.io/v2/owner/sdk/manifests/{DIGEST}"
CHALLENGE = 'Bearer realm="https://ghcr.io/token",service="ghcr.io",scope="repository:owner/sdk:pull"'
TOKEN = "https://ghcr.io/token?service=ghcr.io&scope=repository%3Aowner%2Fsdk%3Apull"


class Answer(io.BytesIO):
    def __init__(self, status=200, body=b"", headers=None):
        super().__init__(body)
        self.status, self.headers = status, headers or {}


def refusal(url, status, headers=None):
    return urllib.error.HTTPError(url, status, "refused", headers or {}, None)


@pytest.fixture
def registry(monkeypatch):
    """Answer requests from a list of (method, url, token) -> answer or exception; record what was asked."""
    asked, answers = [], {}

    def urlopen(request, timeout):
        key = (request.get_method(), request.full_url, request.get_header("Authorization") or "")
        asked.append(key)
        answer = answers[key]
        answer = answer.pop(0) if isinstance(answer, list) else answer
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(resolve_image.urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(resolve_image.time, "sleep", lambda seconds: asked.append(("sleep", seconds)))
    answers["asked"] = asked
    return answers


def public(registry, status=200):
    """A registry like GitHub's: a token for anyone, then the answer to the question."""
    registry["HEAD", MANIFEST, ""] = refusal(MANIFEST, 401, {"Www-Authenticate": CHALLENGE})
    registry["GET", TOKEN, ""] = Answer(body=json.dumps({"token": "anyone"}).encode())
    registry["HEAD", MANIFEST, "Bearer anyone"] = Answer() if status == 200 else refusal(MANIFEST, status)


def outputs(tmp_path, capsys, *options):
    output = tmp_path / "output"
    code = main(["--fallback", FALLBACK, "--output", str(output), *options])
    written = dict(line.split("=", 1) for line in output.read_text().splitlines()) if output.exists() else {}
    return code, written, capsys.readouterr().out


def test_a_prepared_image_anyone_can_pull_is_used(registry, tmp_path, capsys):
    public(registry)
    code, written, out = outputs(tmp_path, capsys, "--image", f" {IMAGE}\n")
    assert code == 0
    assert written == {"image": IMAGE, "source": "prepared", "prepared": "true"}
    assert out == f"::notice title=Prepared image::{IMAGE}\n"
    assert [key[0] for key in registry["asked"]] == ["HEAD", "GET", "HEAD"]


def test_a_registry_that_asks_for_no_token_is_enough(registry, tmp_path, capsys):
    registry["HEAD", MANIFEST, ""] = Answer()
    assert outputs(tmp_path, capsys, "--image", IMAGE)[1]["source"] == "prepared"


@pytest.mark.parametrize("status", [401, 403, 404])
def test_an_image_that_is_not_there_for_anyone_is_the_fallback_at_once(registry, tmp_path, capsys, status):
    public(registry, status)
    code, written, out = outputs(tmp_path, capsys, "--image", IMAGE)
    assert code == 0
    assert written == {"image": FALLBACK, "source": "fallback", "prepared": "false"}
    assert out.startswith("::warning title=No prepared image::") and f"HTTP {status}" in out
    assert f"The job runs in {FALLBACK} and sets itself up." in out
    assert ("sleep", 2) not in registry["asked"]


@pytest.mark.parametrize(
    ("challenge", "reason"),
    [
        ('Basic realm="registry"', "wants credentials"),
        ("", "wants credentials"),
        ('Bearer service="ghcr.io"', "wants credentials"),
        ('Bearer realm="http://ghcr.io/token"', "not an https address"),
    ],
)
def test_a_registry_without_anonymous_tokens_is_the_fallback(registry, tmp_path, capsys, challenge, reason):
    headers = {"WWW-Authenticate": challenge} if challenge else {}
    registry["HEAD", MANIFEST, ""] = refusal(MANIFEST, 401, headers)
    code, written, out = outputs(tmp_path, capsys, "--image", IMAGE)
    assert (code, written["source"]) == (0, "fallback") and reason in out


def test_a_refused_token_is_the_fallback(registry, tmp_path, capsys):
    registry["HEAD", MANIFEST, ""] = refusal(
        MANIFEST, 401, {"WWW-Authenticate": 'Bearer realm="https://t.example/t"'}
    )
    registry["GET", "https://t.example/t?", ""] = refusal("https://t.example/t?", 403)
    code, written, out = outputs(tmp_path, capsys, "--image", IMAGE)
    assert (code, written["source"]) == (0, "fallback") and "no anonymous token (HTTP 403)" in out


def test_another_name_for_the_token_and_none_at_all(registry, tmp_path, capsys):
    public(registry)
    registry["GET", TOKEN, ""] = Answer(body=b'{"access_token": "anyone"}')
    assert outputs(tmp_path, capsys, "--image", IMAGE)[1]["source"] == "prepared"
    registry["GET", TOKEN, ""] = Answer(body=b"{}")
    registry["HEAD", MANIFEST, ""] = [
        refusal(MANIFEST, 401, {"WWW-Authenticate": CHALLENGE}),
        Answer(status=404),
    ]
    assert outputs(tmp_path, capsys, "--image", IMAGE)[1]["source"] == "fallback"


def test_a_registry_that_recovers_is_asked_again(registry, tmp_path, capsys):
    registry["HEAD", MANIFEST, ""] = [OSError("timed out"), refusal(MANIFEST, 503), Answer()]
    code, written, _ = outputs(tmp_path, capsys, "--image", IMAGE)
    assert (code, written["source"]) == (0, "prepared")
    assert registry["asked"].count(("sleep", 2)) == 2


def test_a_registry_that_does_not_answer_is_the_fallback_after_the_attempts(registry, tmp_path, capsys):
    registry["HEAD", MANIFEST, ""] = urllib.error.URLError("no route")
    code, written, out = outputs(tmp_path, capsys, "--image", IMAGE, "--attempts", "2")
    assert code == 0
    assert written == {"image": FALLBACK, "source": "fallback", "prepared": "false"}
    assert "no answer from the registry in 2 attempts" in out and "no route" in out
    assert [key[0] for key in registry["asked"]] == ["HEAD", "sleep", "HEAD"]


def test_an_answer_that_is_no_token_counts_as_no_answer(registry, tmp_path, capsys):
    public(registry)
    registry["GET", TOKEN, ""] = [Answer(body=b"<html>"), Answer(body=b'{"token": "anyone"}')]
    registry["HEAD", MANIFEST, ""] = [
        refusal(MANIFEST, 401, {"WWW-Authenticate": CHALLENGE}) for _ in range(2)
    ]
    assert outputs(tmp_path, capsys, "--image", IMAGE)[1]["source"] == "prepared"


@pytest.mark.parametrize(
    ("options", "reason"),
    [
        (["--image", IMAGE, "--force-fallback", "true"], "the fallback was asked for"),
        ([], "no prepared image is named"),
        (["--image", "  "], "no prepared image is named"),
        (["--image", "ghcr.io/owner/sdk:latest"], "not registry/name@sha256:<digest>"),
        (["--image", f"sdk@{DIGEST}"], "not registry/name@sha256:<digest>"),
        (["--image", f"ghcr.io/Owner/sdk@{DIGEST}"], "not registry/name@sha256:<digest>"),
        (["--image", f"ghcr.io/owner/sdk@{DIGEST}0"], "not registry/name@sha256:<digest>"),
    ],
)
def test_nothing_is_asked_without_a_prepared_image_by_digest(registry, tmp_path, capsys, options, reason):
    code, written, out = outputs(tmp_path, capsys, *options)
    assert code == 0
    assert written == {"image": FALLBACK, "source": "fallback", "prepared": "false"}
    assert reason in out and registry["asked"] == []


@pytest.mark.parametrize(
    "fallback", ["", "ubuntu:24.04", "ubuntu@sha256:abc", f"ubuntu@{DIGEST} x", f"@{DIGEST}"]
)
def test_the_fallback_must_be_pinned(registry, tmp_path, capsys, fallback):
    output = tmp_path / "output"
    assert main(["--image", IMAGE, "--fallback", fallback, "--output", str(output)]) == 2
    assert "::error::the fallback must be an image pinned by digest" in capsys.readouterr().out
    assert not output.exists() and registry["asked"] == []


def test_force_fallback_is_true_or_false(registry, tmp_path, capsys):
    code, written, out = outputs(tmp_path, capsys, "--force-fallback", "yes")
    assert (code, written) == (2, {}) and "::error::force-fallback is true or false" in out


def test_the_warning_is_one_workflow_command(registry, tmp_path, capsys):
    _, _, out = outputs(tmp_path, capsys, "--image", "bad\nimage%")
    assert out.count("\n") == 1 and "%25" in out


def test_without_an_output_file_the_lines_are_printed(registry, monkeypatch, capsys):
    monkeypatch.delenv("GITHUB_OUTPUT", raising=False)
    monkeypatch.setattr(sys, "argv", ["resolve_image.py", "--fallback", FALLBACK])
    with pytest.raises(SystemExit) as exit_info:
        runpy.run_path(resolve_image.__file__, run_name="__main__")
    assert exit_info.value.code == 0
    assert capsys.readouterr().out.endswith(f"image={FALLBACK}\nsource=fallback\nprepared=false\n")


def test_no_attempts_is_the_fallback(registry):
    assert resolve(IMAGE, FALLBACK, False, 0, 1) == (FALLBACK, "fallback", "")
    assert registry["asked"] == []
