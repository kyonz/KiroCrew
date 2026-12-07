"""``dashboard.white_label``: the lenient load-time parser and the strict owner-write validator."""

from __future__ import annotations

import json
import logging

import pytest

from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.config.paths import config_dir
from kiro_crew.config.sections_white_label import (
    HIDDEN_SURFACES_MAX,
    PRODUCT_NAME_MAX,
    WHITE_LABEL_EDITABLE_FIELDS,
    WhiteLabelConfig,
    WhiteLabelFieldError,
    validate_white_label_patch,
    white_label_config_from,
    white_label_to_dict,
)

_LOGO = "logo-0123456789ab.png"
_FAVICON = "favicon-0123456789ab.ico"


def test_defaults_are_the_stock_look() -> None:
    cfg = white_label_config_from(None)
    assert cfg == WhiteLabelConfig()
    assert not cfg.active
    assert cfg.show_powered_by is True
    assert cfg.brand_accent is True
    assert cfg.hidden_surfaces == []


@pytest.mark.parametrize(
    "raw",
    [
        {"product_name": "Acme"},
        {"logo": _LOGO},
        {"favicon": _FAVICON},
        {"theme_color": "#112233"},
    ],
)
def test_each_look_field_makes_branding_active(raw: dict) -> None:
    assert white_label_config_from(raw).active


@pytest.mark.parametrize(
    "raw",
    [
        {"lock_theme": True},
        {"hidden_surfaces": ["memory"]},
        {"support_url": "https://help.example.com"},
        {"short_name": "Acme"},
        {"show_powered_by": False},
        {"brand_accent": False},
    ],
)
def test_the_other_fields_leave_the_stock_look(raw: dict) -> None:
    assert not white_label_config_from(raw).active


def test_a_full_valid_section_reads_back_normalised() -> None:
    cfg = white_label_config_from(
        {
            "product_name": "  Acme Agent  ",
            "short_name": "Acme",
            "logo": _LOGO,
            "favicon": _FAVICON,
            "theme_color": "#AABBCC",
            "brand_accent": False,
            "lock_theme": True,
            "hidden_surfaces": ["memory", "apps", "memory"],
            "support_url": "https://help.example.com/kb",
            "show_powered_by": False,
            "managed_fields": ["support_url", "product_name"],
        }
    )
    assert white_label_to_dict(cfg) == {
        "product_name": "Acme Agent",
        "short_name": "Acme",
        "logo": _LOGO,
        "favicon": _FAVICON,
        "theme_color": "#aabbcc",
        "brand_accent": False,
        "lock_theme": True,
        "hidden_surfaces": ["memory", "apps"],
        "support_url": "https://help.example.com/kb",
        "show_powered_by": False,
        "managed_fields": ["product_name", "support_url"],
    }


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("product_name", "x" * (PRODUCT_NAME_MAX + 1)),
        ("product_name", "bad\x07name"),
        ("product_name", 7),
        ("short_name", "x" * 17),
        ("logo", "../../etc/passwd"),
        ("logo", _FAVICON),
        ("favicon", "favicon-0123456789ab.svg"),
        ("theme_color", "red"),
        ("theme_color", "#12345"),
        ("hidden_surfaces", "memory"),
        ("hidden_surfaces", ["Memory"]),
        ("hidden_surfaces", ["x"] * (HIDDEN_SURFACES_MAX + 1)),
        ("support_url", "http://help.example.com"),
        ("support_url", "javascript:alert(1)"),
        ("support_url", "https://user:pw@help.example.com"),
        ("support_url", "https://help.example.com:99999"),
        ("lock_theme", "yes"),
        ("brand_accent", "no"),
    ],
)
def test_a_hand_edited_value_that_breaks_its_rule_reads_as_the_default(
    key: str, value: object, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.WARNING, logger="kiro_crew.config.loader"):
        cfg = white_label_config_from({key: value})
    assert getattr(cfg, key) == getattr(WhiteLabelConfig(), key)
    if key not in ("lock_theme", "brand_accent"):
        assert f"dashboard.white_label.{key}" in caplog.text


def test_a_non_object_section_reads_as_defaults() -> None:
    assert white_label_config_from(["not", "an", "object"]) == WhiteLabelConfig()


def test_the_validator_normalises_an_owner_patch() -> None:
    assert validate_white_label_patch(
        {"product_name": " Acme ", "theme_color": "#ABCDEF", "hidden_surfaces": ["a", "a"]}
    ) == {"product_name": "Acme", "theme_color": "#abcdef", "hidden_surfaces": ["a"]}


def test_the_validator_accepts_clearing_every_string() -> None:
    body = {"product_name": "", "short_name": "", "theme_color": "", "support_url": ""}
    assert validate_white_label_patch(body) == body


@pytest.mark.parametrize("field", ["logo", "favicon", "unknown", "active"])
def test_the_validator_refuses_fields_the_owner_route_does_not_edit(field: str) -> None:
    with pytest.raises(WhiteLabelFieldError) as info:
        validate_white_label_patch({field: ""})
    assert info.value.field == field


def test_the_validator_names_the_field_it_refuses() -> None:
    with pytest.raises(WhiteLabelFieldError) as info:
        validate_white_label_patch({"product_name": "ok", "support_url": "ftp://x"})
    assert info.value.field == "support_url"


def test_the_validator_refuses_a_non_object_body() -> None:
    with pytest.raises(WhiteLabelFieldError):
        validate_white_label_patch(["product_name"])


def test_the_editable_fields_exclude_the_assets() -> None:
    assert set(WHITE_LABEL_EDITABLE_FIELDS) == set(WhiteLabelConfig.__dataclass_fields__) - {
        "logo",
        "favicon",
        "managed_fields",
    }


def test_managed_fields_are_never_owner_editable_and_read_leniently() -> None:
    with pytest.raises(WhiteLabelFieldError) as refused:
        validate_white_label_patch({"managed_fields": []})
    assert refused.value.field == "managed_fields"
    assert white_label_config_from({"managed_fields": ["favicon"]}).managed_fields == []
    assert white_label_config_from({"managed_fields": "logo"}).managed_fields == []


def test_the_loader_builds_the_section_from_config_json() -> None:
    path = config_dir() / "config.json"
    path.write_text(
        json.dumps({"dashboard": {"white_label": {"product_name": "Acme", "lock_theme": True}}}),
        encoding="utf-8",
    )
    cfg = KiroCrewConfig.load()
    assert cfg.dashboard.white_label.product_name == "Acme"
    assert cfg.dashboard.white_label.lock_theme is True
    assert cfg.to_dict()["dashboard"]["white_label"]["product_name"] == "Acme"


def test_the_owner_may_turn_the_brand_accent_off_and_only_with_a_boolean() -> None:
    assert "brand_accent" in WHITE_LABEL_EDITABLE_FIELDS
    assert validate_white_label_patch({"brand_accent": False}) == {"brand_accent": False}
    with pytest.raises(WhiteLabelFieldError) as excinfo:
        validate_white_label_patch({"brand_accent": "off"})
    assert excinfo.value.field == "brand_accent"
