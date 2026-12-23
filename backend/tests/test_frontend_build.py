from __future__ import annotations

import subprocess

import httpx

from conftest import FRONTEND_DIR, STATIC_INDEX


def test_build_output_is_served(serve_process: tuple[subprocess.Popen[str], int]) -> None:
    subprocess.run(["npm", "run", "build"], cwd=FRONTEND_DIR, check=True)
    assert STATIC_INDEX.is_file()

    _process, port = serve_process
    built = STATIC_INDEX.read_text(encoding="utf-8")
    response = httpx.get(f"http://127.0.0.1:{port}/", timeout=5.0)

    assert response.status_code == 200
    assert response.text == built
    assert 'id="app"' in response.text
