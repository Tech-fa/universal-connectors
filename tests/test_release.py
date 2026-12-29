from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT = REPO_ROOT / "scripts" / "release_version.py"
BUHO = REPO_ROOT / "buho"


def git(repo: Path, *args: str) -> None:
    identity = ["-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false"]
    subprocess.run(["git", *identity, *args], cwd=repo, check=True, capture_output=True)


def commit(repo: Path, name: str, text: str) -> None:
    path = repo / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    git(repo, "add", ".")
    git(repo, "commit", "-m", name)


def release(repo: Path, *args: str) -> list[str]:
    script = repo / "scripts" / "release_version.py"
    return subprocess.check_output([sys.executable, str(script), *args], text=True).split()


def test_version_counts_changes_to_the_image(tmp_path: Path) -> None:
    git(tmp_path, "init", "-b", "main")
    commit(tmp_path, "scripts/release_version.py", SCRIPT.read_text(encoding="utf-8"))
    commit(tmp_path, "backend/pyproject.toml", '[project]\nversion = "0.1.0"\n')
    assert release(tmp_path) == ["version=0.1.0", "release=true"]
    git(tmp_path, "tag", "v0.1.0")
    commit(tmp_path, "README.md", "docs only")
    assert release(tmp_path) == ["version=0.1.0", "release=false"]
    commit(tmp_path, "backend/app/a.py", "a = 1\n")
    commit(tmp_path, "frontend/a.ts", "a\n")
    assert release(tmp_path, "--write") == ["version=0.1.2", "release=true"]
    assert 'version = "0.1.2"' in (tmp_path / "backend/pyproject.toml").read_text(encoding="utf-8")
    git(tmp_path, "checkout", ".")
    # An older commit must not take `latest` back.
    git(tmp_path, "tag", "v0.1.10")
    assert release(tmp_path) == ["version=0.1.2", "release=false"]


def test_only_a_push_to_main_that_passed_ci_is_published() -> None:
    text = (REPO_ROOT / ".github" / "workflows" / "image.yml").read_text(encoding="utf-8")
    assert "workflows: [CI]" in text and "branches: [main]" in text
    for condition in (
        "workflow_run.conclusion == 'success'",
        "workflow_run.event == 'push'",
        "workflow_run.head_repository.full_name == github.repository",
    ):
        assert condition in text
    assert "pull_request" not in text


def test_buho_sets_every_variable_the_compose_file_needs() -> None:
    app = json.loads((BUHO / "buho.json").read_text(encoding="utf-8"))
    compose = (BUHO / "docker-compose.yml").read_text(encoding="utf-8")
    assert set(re.findall(r"\$\{([A-Z_]+)", compose)) <= set(app["env"])
    assert "build:" not in compose
    for name in app["files"]:
        assert (BUHO / name).is_file()
    # 43 letters and digits with one "=" are base64 of 32 bytes, which MASTER_KEYS needs.
    assert app["generated"]["masterKey"] == {**app["generated"]["masterKey"], "length": 43, "keep": "forever"}
    assert app["env"]["MASTER_KEYS"] == "{{generated.masterKey}}="
