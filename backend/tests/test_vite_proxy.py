from __future__ import annotations

import os
import subprocess

import httpx

from conftest import CONNECTORS_BIN, FRONTEND_DIR, free_port, settings_environ, wait_for_http

VITE_CONFIG = FRONTEND_DIR / "vite.config.ts"


def test_vite_config_lists_proxy_prefixes() -> None:
    config = VITE_CONFIG.read_text(encoding="utf-8")
    for prefix in ("/api", "/docs", "/redoc", "/openapi.json", "/llms.txt", "/mcp"):
        assert prefix in config
    assert "-integration" in config


def test_vite_proxies_api_docs_and_connector_paths() -> None:
    backend_port = free_port()
    vite_port = free_port()
    backend = subprocess.Popen(
        [
            str(CONNECTORS_BIN),
            "serve",
            "--host",
            "127.0.0.1",
            "--port",
            str(backend_port),
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        env=settings_environ(),
    )
    env = os.environ.copy()
    env["CONNECTORS_BACKEND_URL"] = f"http://127.0.0.1:{backend_port}"
    vite = subprocess.Popen(
        [
            "npm",
            "run",
            "dev",
            "--",
            "--host",
            "127.0.0.1",
            "--port",
            str(vite_port),
            "--strictPort",
        ],
        cwd=FRONTEND_DIR,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        env=env,
    )
    try:
        wait_for_http(f"http://127.0.0.1:{backend_port}/docs")
        wait_for_http(f"http://127.0.0.1:{vite_port}/")

        vite_index = httpx.get(f"http://127.0.0.1:{vite_port}/", timeout=5.0)
        assert vite_index.status_code == 200
        assert 'id="app"' in vite_index.text

        # An error body holds the request id, so both calls send the same one.
        headers = {"X-Request-Id": "proxied-and-direct"}
        for path in ("/api", "/docs", "/llms.txt", "/mcp", "/demo-integration/abc/ping"):
            proxied = httpx.get(f"http://127.0.0.1:{vite_port}{path}", headers=headers, timeout=5.0)
            direct = httpx.get(f"http://127.0.0.1:{backend_port}{path}", headers=headers, timeout=5.0)
            assert proxied.status_code == direct.status_code
            assert proxied.text == direct.text
            assert proxied.text != vite_index.text
            if path != "/docs":
                assert 'id="app"' not in proxied.text
    finally:
        for process in (vite, backend):
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)
