from __future__ import annotations

import subprocess

import httpx

from conftest import listening_ports


def test_serve_api_docs_and_spa(serve_process: tuple[subprocess.Popen[str], int]) -> None:
    process, port = serve_process
    base = f"http://127.0.0.1:{port}"

    root = httpx.get(f"{base}/", timeout=5.0)
    assert root.status_code == 200
    assert root.headers["content-type"].startswith("text/html")
    assert 'id="app"' in root.text

    docs = httpx.get(f"{base}/docs", timeout=5.0)
    assert docs.status_code == 200
    assert "swagger" in docs.text.lower() or "openapi" in docs.text.lower()

    missing_api = httpx.get(f"{base}/api/no-such-route", timeout=5.0)
    assert missing_api.text != root.text
    assert 'id="app"' not in missing_api.text
    assert "text/html" not in missing_api.headers.get("content-type", "")

    ports = listening_ports(process.pid)
    assert ports == {port}


def test_history_fallback(serve_process: tuple[subprocess.Popen[str], int]) -> None:
    _process, port = serve_process
    base = f"http://127.0.0.1:{port}"

    root = httpx.get(f"{base}/", timeout=5.0)
    fallback = httpx.get(f"{base}/integrations/example", timeout=5.0)

    assert fallback.status_code == 200
    assert fallback.text == root.text
