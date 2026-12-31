from __future__ import annotations

from pathlib import Path

APP_DIR = Path(__file__).resolve().parents[1] / "app"
CONNECTORS_DIR = APP_DIR / "connectors"
REGISTRY = CONNECTORS_DIR / "registry.py"
# What each connector package may name and nothing else in the app may.
NEEDLES = {
    "gmail": ("gmail", "google mail"),
    "google_calendar": ("google calendar", "google-calendar", "google_calendar"),
    # The core links to pages on GitHub, so the name alone says nothing.
    "github": ("api.github.com", "github-integration", "github.repository", "connectors.github"),
}


def test_core_is_generic() -> None:
    matches: list[str] = []
    for path in sorted(APP_DIR.rglob("*.py")):
        text = path.read_text(encoding="utf-8").lower()
        for package, needles in NEEDLES.items():
            if CONNECTORS_DIR / package in path.parents:
                continue
            if path == REGISTRY:
                text = text.replace(f"app.connectors.{package}", "")  # its one line in CONNECTORS
            if any(needle in text for needle in needles):
                matches.append(f"{path.relative_to(APP_DIR)} names {package}")
    assert matches == []
