from __future__ import annotations

from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = REPO_ROOT / ".github" / "workflows" / "ci.yml"
CI_SCRIPT = REPO_ROOT / "scripts" / "ci.sh"


def workflow_text() -> str:
    assert WORKFLOW.is_file(), "CI workflow must live at .github/workflows/ci.yml"
    return WORKFLOW.read_text(encoding="utf-8")


def pull_request_block(text: str) -> str:
    lines = text.splitlines()
    start = None
    for index, line in enumerate(lines):
        if line.startswith("  pull_request:"):
            start = index
            break
    assert start is not None, "workflow must trigger on pull_request"
    block = [lines[start]]
    for line in lines[start + 1 :]:
        if line and not line.startswith(" ") and not line.startswith("\t"):
            break
        if line.startswith("  ") and not line.startswith("    ") and line.strip().endswith(":"):
            break
        block.append(line)
    return "\n".join(block)


def test_ci_workflow_runs_on_every_pull_request() -> None:
    text = workflow_text()
    block = pull_request_block(text)
    assert "branches:" not in block, "CI must run for pull requests targeting any branch"
    assert "branches-ignore:" not in block
    assert "paths:" not in block, "CI must run for every pull request, including docs-only changes"
    assert "paths-ignore:" not in block


def test_ci_workflow_runs_repo_tests_and_project_suite() -> None:
    text = workflow_text()
    assert "bash scripts/ci.sh" in text, "CI must run the shared test script"
    assert CI_SCRIPT.is_file(), "scripts/ci.sh must exist so new agents have one place to extend"
    script = CI_SCRIPT.read_text(encoding="utf-8")
    assert "pytest tests" in script, (
        "CI must run the repo pytest suite so new agents can add tests under tests/"
    )
    assert "scripts/test.sh" in script, (
        "CI must run scripts/test.sh when that project suite is present"
    )


def test_project_suite_runs_every_check() -> None:
    script = (REPO_ROOT / "scripts" / "test.sh").read_text(encoding="utf-8")
    for command in ("ruff check", "mypy", "pytest", "eslint", "vue-tsc", "vitest run"):
        assert command in script, f"scripts/test.sh must run {command}"


def test_ci_workflow_runs_backend_and_frontend_in_parallel() -> None:
    text = workflow_text()
    assert "bash scripts/ci.sh backend" in text
    assert "bash scripts/ci.sh frontend" in text
    assert "needs:" not in text, "the two jobs must not wait for each other"
    assert "image: postgres:16" in text
    assert "node-version-file: frontend/package.json" in text
    assert "secrets." not in text, "CI must not need secrets"


def test_ci_workflow_uses_read_only_token() -> None:
    text = workflow_text()
    assert "contents: read" in text
    assert "pull_request_target" not in text
