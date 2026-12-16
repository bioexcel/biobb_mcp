"""The HTTP extras of the server (landing page, logo, health), against a real server process."""

import json
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest


@pytest.fixture(scope="module")
def base_url(tmp_path_factory):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    exe = Path(sys.executable).parent / "biobb-mcp"
    proc = subprocess.Popen([str(exe), "--transport", "streamable-http", "--port", str(port),
                             "--bundles-dir", str(tmp_path_factory.mktemp("bundles"))],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    url = f"http://127.0.0.1:{port}"
    for _ in range(100):
        try:
            urllib.request.urlopen(url + "/health", timeout=1)
            break
        except OSError:
            time.sleep(0.2)
    yield url
    proc.terminate()
    proc.wait(timeout=10)


def _get(url):
    try:
        with urllib.request.urlopen(url, timeout=10) as r:
            return r.status, r.headers.get("Content-Type", ""), r.read()
    except urllib.error.HTTPError as e:
        return e.code, "", b""


def test_landing_page_shows_the_logo(base_url):
    status, ctype, body = _get(base_url + "/")
    assert status == 200 and "text/html" in ctype
    page = body.decode()
    assert 'src="static/biobb_logo.png"' in page  # relative: works behind the /biobb-mcp/ proxy prefix
    assert 'href="static/biobb_icon.png"' in page
    assert "/mcp" in page


def test_logo_files_are_served(base_url):
    for name in ("biobb_logo.png", "biobb_icon.png"):
        status, ctype, body = _get(f"{base_url}/static/{name}")
        assert status == 200 and ctype == "image/png"
        assert body[:8] == b"\x89PNG\r\n\x1a\n"


def test_only_listed_static_files(base_url):
    for path in ("/static/server.py", "/static/..%2Fserver.py", "/static/catalog.json", "/static/"):
        assert _get(base_url + path)[0] == 404, path


def _request(url, method="GET", body=None, headers=None, timeout=10):
    req = urllib.request.Request(url, data=body, method=method, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.headers, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.headers, e.read()


def test_get_on_mcp_endpoint_is_405(base_url):
    # stateless server, no event stream: 405 at once (the spec's answer), not a stream that stays open and empty
    for path in ("/mcp", "/mcp/"):
        for method in ("GET", "HEAD"):
            t = time.time()
            status, headers, body = _request(base_url + path, method=method, headers={"Accept": "text/event-stream"}, timeout=5)
            assert status == 405, (path, method, status)
            assert headers.get("Allow") == "POST", headers
            assert time.time() - t < 3
            if method == "GET":
                assert b"no event stream" in body


def test_post_on_mcp_endpoint_still_works(base_url):
    init = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
            "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "test", "version": "0"}}}
    status, headers, body = _request(base_url + "/mcp", method="POST", body=json.dumps(init).encode(),
                                     headers={"Content-Type": "application/json", "Accept": "application/json, text/event-stream"})
    assert status == 200, (status, body[:200])
    assert json.loads(body)["result"]["serverInfo"]["name"] == "biobb"
    tools = {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}
    status, headers, body = _request(base_url + "/mcp", method="POST", body=json.dumps(tools).encode(),
                                     headers={"Content-Type": "application/json", "Accept": "application/json, text/event-stream",
                                              "MCP-Protocol-Version": "2025-06-18"})
    assert status == 200 and len(json.loads(body)["result"]["tools"]) == 7
