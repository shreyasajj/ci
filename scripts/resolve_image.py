"""Choose the image a job runs in: a prepared one when its registry has it, else the fallback.

A prepared image is a base image with a setup already run in it. A job that names it in
`container:` cannot start when the registry does not hand it out, so a job before it asks first:

    resolve_image.py --image ghcr.io/owner/name@sha256:<digest> --fallback ubuntu:24.04@sha256:<digest>

and writes `image`, `source` (prepared or fallback) and `prepared` (true or false) to $GITHUB_OUTPUT.
Both are named by digest, never by a tag that moves. The registry is asked without credentials, as a
pull request from a fork would pull. No prepared image given, one that is not there, a registry that
does not answer: each is the fallback with a warning that says why, and never an error, because the
job that follows then sets itself up as it did before there were prepared images.
"""

import argparse
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

from annotations import escape_data

DIGEST = r"sha256:[0-9a-f]{64}"
PREPARED_RE = re.compile(
    rf"(?P<registry>[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+)"
    rf"/(?P<name>[a-z0-9]+([._-]+[a-z0-9]+)*(/[a-z0-9]+([._-]+[a-z0-9]+)*)*)@(?P<digest>{DIGEST})"
)
FALLBACK_RE = re.compile(rf"[A-Za-z0-9][A-Za-z0-9._/:-]*@{DIGEST}")
ACCEPT = (
    "application/vnd.oci.image.index.v1+json, application/vnd.oci.image.manifest.v1+json, "
    "application/vnd.docker.distribution.manifest.list.v2+json, "
    "application/vnd.docker.distribution.manifest.v2+json"
)
CHALLENGE_RE = re.compile(r'(\w+)="([^"]*)"')


class Unavailable(Exception):
    """The registry answered, and the image is not there for an anonymous pull."""


def request(url: str, timeout: float, method: str = "GET", token: str = "") -> tuple[int, dict, bytes]:
    """Return status, headers and body of an https request; a refusal is an answer, not an error."""
    if not url.startswith("https://"):
        raise Unavailable(f"not an https address: {url}")
    headers = {"Accept": ACCEPT, "User-Agent": "ci-resolve-image"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    asked = urllib.request.Request(url, method=method, headers=headers)
    try:
        with urllib.request.urlopen(asked, timeout=timeout) as answer:
            return answer.status, dict(answer.headers), answer.read()
    except urllib.error.HTTPError as error:
        return error.code, dict(error.headers), b""


def anonymous_token(challenge: str, timeout: float) -> str:
    """The token a registry gives anyone, from its `WWW-Authenticate: Bearer ...` header."""
    fields = dict(CHALLENGE_RE.findall(challenge))
    if not challenge.lower().startswith("bearer ") or "realm" not in fields:
        raise Unavailable("the registry wants credentials")
    query = urllib.parse.urlencode({key: fields[key] for key in ("service", "scope") if key in fields})
    status, _, body = request(f"{fields['realm']}?{query}", timeout)
    if status != 200:
        raise Unavailable(f"the registry gives no anonymous token (HTTP {status})")
    answer = json.loads(body)
    return answer.get("token") or answer.get("access_token") or ""


def check(image: str, timeout: float) -> None:
    """Return when the registry has the manifest for anyone; raise Unavailable or OSError otherwise."""
    match = PREPARED_RE.fullmatch(image)
    url = f"https://{match['registry']}/v2/{match['name']}/manifests/{match['digest']}"
    status, headers, _ = request(url, timeout, "HEAD")
    if status == 401:
        challenge = next((value for key, value in headers.items() if key.lower() == "www-authenticate"), "")
        status, _, _ = request(url, timeout, "HEAD", anonymous_token(challenge, timeout))
    if status >= 500:
        raise OSError(f"HTTP {status}")
    if status != 200:
        raise Unavailable(f"the registry does not hand it out without credentials (HTTP {status})")


def resolve(image: str, fallback: str, force: bool, attempts: int, timeout: float) -> tuple[str, str, str]:
    """Return (image to use, source, why the fallback or "")."""
    if force:
        return fallback, "fallback", "the fallback was asked for"
    if not image:
        return fallback, "fallback", "no prepared image is named"
    if not PREPARED_RE.fullmatch(image):
        return fallback, "fallback", f"not registry/name@sha256:<digest>: {image!r}"
    reason = ""
    for attempt in range(attempts):
        if attempt:
            time.sleep(2)
        try:
            check(image, timeout)
        except Unavailable as error:
            return fallback, "fallback", f"{image}: {error}"
        except (OSError, ValueError) as error:
            reason = f"{image}: no answer from the registry in {attempt + 1} attempts ({error})"
        else:
            return image, "prepared", ""
    return fallback, "fallback", reason


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--image", default="", help="prepared image, registry/name@sha256:<digest>; may be empty"
    )
    parser.add_argument("--fallback", required=True, help="image@sha256:<digest> the job ran in before")
    parser.add_argument("--force-fallback", default="false", help="true: do not ask, use the fallback")
    parser.add_argument("--attempts", type=int, default=3)
    parser.add_argument("--timeout", type=float, default=5, help="seconds for each request")
    parser.add_argument("--output", default=os.environ.get("GITHUB_OUTPUT"), help="default: $GITHUB_OUTPUT")
    args = parser.parse_args(argv)
    image, fallback = args.image.strip(), args.fallback.strip()
    if not FALLBACK_RE.fullmatch(fallback):
        print("::error::the fallback must be an image pinned by digest (image@sha256:<digest>)")
        return 2
    if args.force_fallback not in ("true", "false"):
        print("::error::force-fallback is true or false")
        return 2
    chosen, source, reason = resolve(
        image, fallback, args.force_fallback == "true", args.attempts, args.timeout
    )
    if source == "prepared":
        print(f"::notice title=Prepared image::{escape_data(chosen)}")
    else:
        message = f"{reason}. The job runs in {chosen} and sets itself up."
        print(f"::warning title=No prepared image::{escape_data(message)}")
    lines = f"image={chosen}\nsource={source}\nprepared={'true' if source == 'prepared' else 'false'}\n"
    if args.output:
        with open(args.output, "a", encoding="utf-8") as handle:
            handle.write(lines)
    else:
        sys.stdout.write(lines)
    return 0


if __name__ == "__main__":
    sys.exit(main())
