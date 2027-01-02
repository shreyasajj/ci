"""Pass real mirrors on at a limited speed per connection, for the drills of ci-install:

    mirror.py KIB_PER_SECOND first|all
    mirror.py withhold HOST

/http/HOST/PATH and /https/HOST/PATH are that address, slowed down; at speed 0 nothing is ever sent.
/mirrorlist?QUERY is Fedora's list for it, with this server as its first mirror or as all of them. Its
names are slow1 to slow4, which the drill gives this machine. The second form is HOST itself, on port 80,
where the indexes of the suites for security updates never arrive and everything else does.
"""

import sys
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PORT = 8000
KEPT = ("range", "if-range", "if-modified-since")
PASSED_ON = ("Content-Type", "Last-Modified", "ETag", "Content-Range", "Accept-Ranges")
withheld = sys.argv[2] if sys.argv[1] == "withhold" else ""
rate, slowed = (100_000 if withheld else int(sys.argv[1])) * 1024, sys.argv[2]


def fedora_mirrors(query: str) -> bytes:
    address = "https://mirrors.fedoraproject.org" + query
    with urllib.request.urlopen(address, timeout=30) as answer:
        real = [line for line in answer.read().decode().splitlines() if line.startswith("http")]
    slow = [f"http://slow{n}:{PORT}/{url.replace('://', '/', 1)}" for n, url in enumerate(real[:4], 1)]
    return "\n".join([slow[0], *real] if slowed == "first" else slow).encode() + b"\n"


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def do_GET(self) -> None:
        if self.path.startswith("/mirrorlist?"):
            body = fedora_mirrors(self.path)
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if not rate or (withheld and "-security/" in self.path):
            time.sleep(3600)
        if withheld:
            self.path = f"/http/{withheld}{self.path}"
        scheme, rest = self.path.lstrip("/").split("/", 1)
        headers = {name: value for name, value in self.headers.items() if name.lower() in KEPT}
        request = urllib.request.Request(f"{scheme}://{rest}", headers=headers)
        try:
            answer = urllib.request.urlopen(request, timeout=60)
        except urllib.error.HTTPError as error:
            answer = error
        except OSError as error:
            print("no answer", self.path, error, flush=True)
            self.close_connection = True
            return
        with answer:
            self.pass_on(answer)

    def pass_on(self, answer) -> None:
        self.send_response(answer.status)
        for name in PASSED_ON:
            if answer.headers.get(name):
                self.send_header(name, answer.headers[name])
        length = answer.headers.get("Content-Length")
        empty = answer.status in (204, 304)
        if length or empty:
            self.send_header("Content-Length", length or "0")
        else:
            self.send_header("Connection", "close")
        self.end_headers()
        start, sent = time.monotonic(), 0
        try:
            while not empty and (chunk := answer.read(max(1024, rate // 10))):
                self.wfile.write(chunk)
                sent += len(chunk)
                time.sleep(max(0, sent / rate - (time.monotonic() - start)))
        except OSError:
            self.close_connection = True

    def log_message(self, *args) -> None:
        pass


ThreadingHTTPServer.request_queue_size = 64
ThreadingHTTPServer(("", 80 if withheld else PORT), Handler).serve_forever()
