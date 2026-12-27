from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict

from app.connectors.base import export_form_schema, ui_field

FIELD_TYPES = (
    "text",
    "secret",
    "textarea",
    "number",
    "boolean",
    "select",
    "multi-select",
    "date",
    "json-file",
)


class FixtureForm(BaseModel):
    model_config = ConfigDict(
        json_schema_extra={
            "x-ui": {
                "steps": [
                    {"id": "main", "title": "Main"},
                    {"id": "advanced", "title": "Advanced"},
                ]
            }
        }
    )

    title: str = ui_field(
        label="Title",
        help="A short title. See [docs](https://example.com/form).",
        field_type="text",
        required=True,
        step="main",
        pattern=r"^[A-Za-z ]+$",
        min_length=2,
        max_length=40,
    )
    api_token: str = ui_field(
        label="API token",
        help="Keep this private. See [tokens](https://example.com/tokens).",
        field_type="secret",
        required=True,
        secret=True,
        step="main",
    )
    notes: str = ui_field(
        label="Notes",
        help="Optional **markdown** notes.",
        field_type="textarea",
        required=False,
        default="",
        step="advanced",
    )
    count: int = ui_field(
        label="Count",
        help="How many items to fetch.",
        field_type="number",
        required=False,
        default=10,
        minimum=1,
        maximum=50,
        step="advanced",
    )
    enabled: bool = ui_field(
        label="Enabled",
        help="Whether the integration is on.",
        field_type="boolean",
        required=False,
        default=True,
        step="advanced",
    )
    region: str = ui_field(
        label="Region",
        help="Pick one region.",
        field_type="select",
        required=True,
        options=["us", "eu"],
        step="main",
    )
    labels: list[str] = ui_field(
        label="Labels",
        help="Pick one or more labels.",
        field_type="multi-select",
        required=False,
        default=[],
        options=["a", "b"],
        step="advanced",
    )
    start_date: str = ui_field(
        label="Start date",
        help="ISO date to start from.",
        field_type="date",
        required=False,
        default=None,
        step="advanced",
    )
    mapping_file: str = ui_field(
        label="Mapping file",
        help="Upload a JSON file.",
        field_type="json-file",
        required=False,
        default=None,
        step="advanced",
    )


def _ui(schema: dict[str, Any], field_name: str) -> dict[str, Any]:
    field_schema = schema["properties"][field_name]
    assert "x-ui" in field_schema, f"{field_name} is missing x-ui"
    hints: dict[str, Any] = field_schema["x-ui"]
    return hints


def test_ui_hints() -> None:
    schema = export_form_schema(FixtureForm)

    assert schema["x-ui"]["steps"]
    assert {step["id"] for step in schema["x-ui"]["steps"]} == {"main", "advanced"}

    exported_types = {_ui(schema, name)["type"] for name in schema["properties"]}
    assert set(FIELD_TYPES) <= exported_types

    title = _ui(schema, "title")
    assert title["label"] == "Title"
    assert "[docs](https://example.com/form)" in title["help"]
    assert title["type"] == "text"
    assert title["required"] is True
    assert title["pattern"] == r"^[A-Za-z ]+$"
    assert title["min"] == 2
    assert title["max"] == 40
    assert title["step"] == "main"

    token = _ui(schema, "api_token")
    assert token["type"] == "secret"
    assert token["secret"] is True
    assert "[tokens](https://example.com/tokens)" in token["help"]

    notes = _ui(schema, "notes")
    assert notes["required"] is False
    assert notes["default"] == ""

    count = _ui(schema, "count")
    assert count["type"] == "number"
    assert count["default"] == 10
    assert count["min"] == 1
    assert count["max"] == 50

    for field_name in schema["properties"]:
        hints = _ui(schema, field_name)
        for key in ("label", "help", "type", "required", "step"):
            assert key in hints, f"{field_name} missing {key}"
        if hints["type"] == "secret":
            assert hints["secret"] is True
