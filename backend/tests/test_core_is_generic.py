from __future__ import annotations

from pathlib import Path

APP_DIR = Path(__file__).resolve().parents[1] / "app"
GMAIL_PACKAGE = APP_DIR / "connectors" / "gmail"
REGISTRY = APP_DIR / "connectors" / "registry.py"
NEEDLES = ("gmail", "google mail")


def test_core_is_generic() -> None:
    matches: list[str] = []
    for path in sorted(APP_DIR.rglob("*.py")):
        if GMAIL_PACKAGE in path.parents or path == GMAIL_PACKAGE:
            continue
        text = path.read_text(encoding="utf-8")
        lowered = text.lower()
        if path == REGISTRY:
            for number, line in enumerate(text.splitlines(), start=1):
                line_lower = line.lower()
                if any(needle in line_lower for needle in NEEDLES) and "app.connectors.gmail" not in line:
                    matches.append(f"{path.relative_to(APP_DIR)}:{number}:{line.strip()}")
            continue
        if any(needle in lowered for needle in NEEDLES):
            matches.append(str(path.relative_to(APP_DIR)))
    assert matches == []
