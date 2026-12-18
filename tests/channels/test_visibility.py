"""Whether a destination opens without signing in, asked the way git would ask.

A security report is never published where anyone can read it (RNF6), so
anything but a clear "sign in first" counts against publishing.
"""

import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

from tychoscope.channels.visibility import Visibility, probe_url, visibility
from tychoscope.config import GitUrl, LocalFolder

GIT_ADVERTISEMENT = "application/x-git-upload-pack-advertisement"


@pytest.fixture(autouse=True)
def no_proxy(monkeypatch):
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy", "ALL_PROXY", "all_proxy"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def server():
    """A web server that answers every request the way a test sets."""
    answer = {"status": 200, "type": GIT_ADVERTISEMENT, "body": b"001e# service=git-upload-pack\n"}
    seen = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append((self.path, dict(self.headers)))
            self.send_response(answer["status"])
            self.send_header("Content-Type", answer["type"])
            self.end_headers()
            self.wfile.write(answer["body"])

        def log_message(self, *args):
            pass

    httpd = HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        yield httpd.server_address[1], answer, seen
    finally:
        httpd.shutdown()
        httpd.server_close()


def url(port):
    return GitUrl(f"http://127.0.0.1:{port}/owner/repo.git")


def test_a_repository_that_answers_anyone_is_public(server):
    port, _, seen = server
    assert visibility(url(port)) is Visibility.PUBLIC
    [(path, headers)] = seen
    assert path == "/owner/repo.git/info/refs?service=git-upload-pack"
    assert "Authorization" not in headers


@pytest.mark.parametrize("status", [401, 403])
def test_a_repository_that_asks_to_sign_in_is_private(server, status):
    port, answer, _ = server
    answer["status"] = status
    assert visibility(url(port)) is Visibility.PRIVATE


@pytest.mark.parametrize("status", [404, 500, 503])
def test_an_answer_that_is_not_sign_in_tells_nothing(server, status):
    # 404 may come from a web server that is not the git server at all.
    port, answer, _ = server
    answer["status"] = status
    assert visibility(url(port)) is Visibility.UNKNOWN


def test_a_page_that_is_not_git_tells_nothing(server):
    # Some servers answer a private repository with a sign-in page and 200.
    port, answer, _ = server
    answer["type"] = "text/html"
    assert visibility(url(port)) is Visibility.UNKNOWN


def test_a_server_that_cannot_be_reached_tells_nothing():
    with HTTPServer(("127.0.0.1", 0), BaseHTTPRequestHandler) as closed:
        port = closed.server_address[1]
    assert visibility(url(port)) is Visibility.UNKNOWN


def test_a_local_folder_is_private(tmp_path):
    assert visibility(LocalFolder(tmp_path)) is Visibility.PRIVATE


def test_a_file_url_is_private(tmp_path):
    assert visibility(GitUrl(Path(tmp_path).as_uri())) is Visibility.PRIVATE


@pytest.mark.parametrize(
    "source",
    [
        GitUrl("file://server/share/repo.git"),
        GitUrl("file:////server/share/repo.git"),
        LocalFolder(Path("//server/share/repo")),
        LocalFolder(Path("\\\\server\\share\\repo")),
    ],
)
def test_a_network_share_tells_nothing(source):
    assert visibility(source) is Visibility.UNKNOWN


@pytest.mark.parametrize(
    "source, probe",
    [
        ("https://github.com/owner/repo.git", "https://github.com/owner/repo.git/info/refs?service=git-upload-pack"),
        ("https://github.com/owner/repo/", "https://github.com/owner/repo/info/refs?service=git-upload-pack"),
        ("git@github.com:owner/repo.git", "https://github.com/owner/repo.git/info/refs?service=git-upload-pack"),
        ("ssh://git@host.example:2222/owner/repo.git", "https://host.example/owner/repo.git/info/refs?service=git-upload-pack"),
        ("ssh://host.example/owner/repo.git", "https://host.example/owner/repo.git/info/refs?service=git-upload-pack"),
    ],
)
def test_ssh_addresses_are_asked_over_https_as_anyone_would(source, probe):
    assert probe_url(GitUrl(source)) == probe
