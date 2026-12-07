"""``dashboard.embedding``: strict origin rules, the lenient loader and the strict writer.

Spec: ``docs/system-specs/modules/embedding.md``.
"""

from __future__ import annotations

import re

import pytest

from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.config.sections import (
    EmbeddingConfig,
    EmbeddingConfigError,
    embedding_config_dict,
    embedding_config_from,
    validate_embedding_update,
)
from kiro_crew.embedding.catalog import COMPONENT_IDS, PROTOCOL, catalog_entries
from kiro_crew.embedding.origins import (
    MAX_ORIGINS,
    OriginError,
    normalize_origin,
    normalize_origin_list,
)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("https://console.example.com", "https://console.example.com"),
        ("HTTPS://Console.Example.COM", "https://console.example.com"),
        ("https://console.example.com/", "https://console.example.com"),
        ("https://console.example.com:443", "https://console.example.com"),
        ("https://console.example.com:8443", "https://console.example.com:8443"),
        ("http://localhost:3000", "http://localhost:3000"),
        ("http://127.0.0.1:80", "http://127.0.0.1"),
        ("  https://a-b.example.io  ", "https://a-b.example.io"),
    ],
)
def test_an_origin_is_normalised_to_what_a_browser_sends(raw: str, expected: str) -> None:
    assert normalize_origin(raw) == expected


@pytest.mark.parametrize(
    "raw",
    [
        "",
        "console.example.com",
        "http://console.example.com",
        "https://*.example.com",
        "https://console.example.com/app",
        "https://console.example.com/?x=1",
        "https://user@console.example.com",
        "https://[::1]:8443",
        "https://-bad.example.com",
        "https://console..example.com",
        "https://console.example.com:0",
        "https://console.example.com:70000",
        "ftp://console.example.com",
        "javascript:alert(1)",
        "https://" + "a" * 300 + ".com",
        42,
        None,
    ],
)
def test_an_origin_that_is_not_exact_https_is_refused(raw: object) -> None:
    with pytest.raises(OriginError):
        normalize_origin(raw)


def test_an_origin_list_dedupes_and_is_bounded() -> None:
    assert normalize_origin_list(["https://a.test", "HTTPS://A.TEST/", "https://b.test"]) == [
        "https://a.test",
        "https://b.test",
    ]
    with pytest.raises(OriginError):
        normalize_origin_list([f"https://h{i}.test" for i in range(MAX_ORIGINS + 1)])
    with pytest.raises(OriginError):
        normalize_origin_list("https://a.test")


def test_the_section_is_off_by_default_and_hangs_off_the_dashboard() -> None:
    cfg = KiroCrewConfig().dashboard.embedding
    assert cfg == EmbeddingConfig()
    assert cfg.enabled is False
    assert cfg.allowed_origins == [] and cfg.components == []
    assert cfg.token_ttl_seconds == 3600 and cfg.allow_theme_overrides is True


def test_the_loader_drops_what_would_widen_framing() -> None:
    cfg = embedding_config_from(
        {
            "enabled": "yes",
            "allowed_origins": ["https://ok.test", "http://plain.test", "*", 7, "https://ok.test"],
            "components": ["chat", "nope", "chat", "sessions"],
            "token_ttl_seconds": 999999,
            "allow_theme_overrides": "no",
        }
    )
    assert cfg.enabled is False
    assert cfg.allowed_origins == ["https://ok.test"]
    assert cfg.components == ["chat", "sessions"]
    assert cfg.token_ttl_seconds == 86400
    assert cfg.allow_theme_overrides is True


@pytest.mark.parametrize("raw", [None, [], "on", 3])
def test_a_malformed_section_reads_as_every_default(raw: object) -> None:
    assert embedding_config_from(raw) == EmbeddingConfig()


def test_the_loader_caps_the_origin_list() -> None:
    raw = {"allowed_origins": [f"https://h{i}.test" for i in range(MAX_ORIGINS + 5)]}
    assert len(embedding_config_from(raw).allowed_origins) == MAX_ORIGINS


def test_enabled_reads_on_only_for_a_literal_true() -> None:
    assert embedding_config_from({"enabled": True}).enabled is True
    assert embedding_config_from({"enabled": 1}).enabled is False


def test_the_writer_accepts_a_partial_update_and_normalises_it() -> None:
    updates = validate_embedding_update(
        {
            "enabled": True,
            "allowed_origins": ["HTTPS://Console.Test/", "https://console.test"],
            "components": ["sessions", "chat"],
            "token_ttl_seconds": 600,
        }
    )
    assert updates == {
        "enabled": True,
        "allowed_origins": ["https://console.test"],
        "components": ["chat", "sessions"],
        "token_ttl_seconds": 600,
    }
    assert validate_embedding_update({}) == {}


@pytest.mark.parametrize(
    ("body", "field"),
    [
        ({"enabled": "true"}, "enabled"),
        ({"allow_theme_overrides": 1}, "allow_theme_overrides"),
        ({"allowed_origins": "https://a.test"}, "allowed_origins"),
        ({"allowed_origins": ["https://*.a.test"]}, "allowed_origins"),
        ({"allowed_origins": [f"https://h{i}.test" for i in range(33)]}, "allowed_origins"),
        ({"components": ["chat", "terminal"]}, "components"),
        ({"components": "chat"}, "components"),
        ({"token_ttl_seconds": 59}, "token_ttl_seconds"),
        ({"token_ttl_seconds": 86401}, "token_ttl_seconds"),
        ({"token_ttl_seconds": True}, "token_ttl_seconds"),
        ({"surprise": 1}, "surprise"),
    ],
)
def test_the_writer_refuses_and_names_the_field(body: dict, field: str) -> None:
    with pytest.raises(EmbeddingConfigError) as info:
        validate_embedding_update(body)
    assert info.value.field == field


def test_the_writer_refuses_a_non_object() -> None:
    with pytest.raises(EmbeddingConfigError):
        validate_embedding_update(["enabled"])


def test_the_api_shape_names_every_field() -> None:
    assert set(embedding_config_dict(EmbeddingConfig())) == {
        "enabled",
        "allowed_origins",
        "components",
        "token_ttl_seconds",
        "allow_theme_overrides",
    }


def test_the_catalogue_is_the_shared_contract() -> None:
    assert PROTOCOL == "kirocrew-embed/1"
    assert "chat" in COMPONENT_IDS  # the one component a session id can open
    assert len(set(COMPONENT_IDS)) == len(COMPONENT_IDS)
    assert all(re.fullmatch(r"[a-z]+", cid) for cid in COMPONENT_IDS)
    entries = catalog_entries(True, ["sessions"])
    assert [e["id"] for e in entries] == list(COMPONENT_IDS)
    assert {e["id"]: e["enabled"] for e in entries}["sessions"] is True
    assert {e["id"]: e["enabled"] for e in entries}["chat"] is False
    assert all(e["path"] == f"/embed/{e['id']}" for e in entries)
    assert not any(e["enabled"] for e in catalog_entries(False, []))
    assert all(e["enabled"] for e in catalog_entries(True, []))
