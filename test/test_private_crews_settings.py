"""Private Shared Crews settings: the schema migration, the merge over server.json,
sealed ``vault:`` secrets, saving and reverting a section, and the lockout guard."""

from __future__ import annotations

import copy
import sqlite3
from pathlib import Path

import pytest
from private_crews_helpers import IDP_ISSUER, Clock, raw_config

from kiro_crew.private_crews import store as store_module
from kiro_crew.private_crews.config import (
    ConfigError,
    VaultRef,
    parse_config,
    resolve_secret,
)
from kiro_crew.private_crews.passwords import hash_password
from kiro_crew.private_crews.secret_box import SecretBox
from kiro_crew.private_crews.settings import (
    SECTIONS_BY_ID,
    Settings,
    SettingsError,
    merged_raw,
    secret_hint,
)
from kiro_crew.private_crews.store import SCHEMA_VERSION, Store, StoreError

E2B_PROFILE = {
    "id": "cloud",
    "backend": "e2b",
    "e2b": {"template": "crew", "api_key": {"set": "e2b_live_key_0123456789"}},
    "env": {"MODEL_KEY": {"set": "model-secret-abcdefgh"}, "PLAIN": "hello"},
}


@pytest.fixture
def home(tmp_path: Path) -> Path:
    return tmp_path


def settings_for(home: Path, raw: dict | None = None) -> tuple[Settings, Store]:
    store = Store.open(home, clock=Clock())
    config = parse_config(raw or raw_config(), home)
    return Settings(config, store, SecretBox.for_home(home)), store


def local_admin(store: Store) -> None:
    store.create_first_admin(
        username="root", email="", name="Root", password_hash=hash_password("correct horse battery")
    )


# -- the schema --------------------------------------------------------------------------


def test_a_version_one_database_takes_the_new_step_and_keeps_its_rows(home: Path) -> None:
    path = home / store_module.DB_FILE
    db = sqlite3.connect(str(path))
    db.executescript(store_module.MIGRATIONS[0])
    db.execute("INSERT INTO meta (key, value) VALUES ('schema', '1')")
    db.execute(
        "INSERT INTO members (id, provider, issuer, subject, created_at, last_seen_at)"
        " VALUES ('m-x', 'corp', 'i', 's', 1, 1)"
    )
    db.commit()
    db.close()
    store = Store.open(home)
    try:
        assert store.member("m-x") is not None
        tables = {r["name"] for r in store._all("SELECT name FROM sqlite_master")}
        assert {"settings", "vault", "local_accounts", "password_links"} <= tables
        version = store._one("SELECT value FROM meta WHERE key = 'schema'")
        assert version is not None and version["value"] == str(SCHEMA_VERSION)
    finally:
        store.close()


def test_a_database_from_a_newer_server_is_refused(home: Path) -> None:
    Store.open(home).close()
    db = sqlite3.connect(str(home / store_module.DB_FILE))
    db.execute("UPDATE meta SET value = '99' WHERE key = 'schema'")
    db.commit()
    db.close()
    with pytest.raises(StoreError, match="unknown schema"):
        Store.open(home)


def test_every_migration_is_its_own_step() -> None:
    assert len(store_module.MIGRATIONS) == SCHEMA_VERSION
    assert "CREATE TABLE IF NOT EXISTS settings" in store_module.MIGRATIONS[1]
    assert "CREATE TABLE IF NOT EXISTS settings" not in store_module.MIGRATIONS[0]


# -- the merge ---------------------------------------------------------------------------


def test_a_saved_section_replaces_only_its_own_keys() -> None:
    source = raw_config()
    saved = {"sign_in": {"providers": [], "session_hours": 2}, "limits": {"crews_per_member": 9}}
    merged = merged_raw(source, saved)
    assert merged["auth"] == {"providers": [], "session_hours": 2, "dev_login": True}
    assert merged["limits"] == {"crews_per_member": 9}
    assert merged["sandboxes"] == source["sandboxes"]
    assert source == raw_config()


def test_the_file_applies_until_a_section_is_saved(home: Path) -> None:
    settings, store = settings_for(home)
    view = settings.view("sign_in")
    assert view["source"] == "file" and view["file_sets"] is True
    assert view["settings"]["providers"][0]["id"] == "corp"
    assert settings.view("limits")["source"] == "default"
    local_admin(store)
    settings.save("limits", {"crews_per_member": 3}, "m-admin")
    assert settings.view("limits")["source"] == "saved"
    assert settings.effective().crews_per_member == 3
    settings.revert("limits")
    assert settings.effective().crews_per_member == 5


def test_a_bootstrap_key_cannot_be_saved_through_a_section(home: Path) -> None:
    settings, store = settings_for(home)
    local_admin(store)
    with pytest.raises(SettingsError, match="unknown keys: dev_login"):
        settings.save("sign_in", {"dev_login": False}, "m-admin")


def test_a_save_is_validated_by_the_config_reader(home: Path) -> None:
    settings, store = settings_for(home)
    local_admin(store)
    with pytest.raises(SettingsError, match="branding.accent_color") as caught:
        settings.save("branding", {"accent_color": "red"}, "m-admin")
    assert caught.value.code == "invalid_settings"
    with pytest.raises(SettingsError, match="never the secret"):
        settings.save(
            "sign_in",
            {
                "providers": [
                    {"id": "x", "issuer": IDP_ISSUER, "client_id": "c", "client_secret": "plain"}
                ]
            },
            "m-admin",
        )
    assert store.saved_sections() == {}


# -- the vault ---------------------------------------------------------------------------


def test_a_typed_secret_is_sealed_and_opens_only_through_its_reference(home: Path) -> None:
    settings, store = settings_for(home)
    local_admin(store)
    profiles = copy.deepcopy(raw_config()["sandboxes"]["profiles"]) + [copy.deepcopy(E2B_PROFILE)]
    config, changed = settings.save("sandboxes", {"profiles": profiles}, "m-admin")
    assert changed["secrets_set"] == [
        "sandboxes.profiles.cloud.e2b.api_key",
        "sandboxes.profiles.cloud.env.MODEL_KEY",
    ]
    cloud = config.profile("cloud")
    assert cloud is not None
    key = cloud.settings["api_key"]
    assert key == "vault:sandboxes.profiles.cloud.e2b.api_key" and isinstance(key, VaultRef)
    assert resolve_secret(key) == "e2b_live_key_0123456789"
    assert resolve_secret(str(cloud.env["MODEL_KEY"])) == "model-secret-abcdefgh"
    assert cloud.env["PLAIN"] == "hello"
    assert copy.deepcopy(key) is key
    dump = "".join(r["sealed"] + r["hint"] for r in store._all("SELECT * FROM vault"))
    dump += "".join(r["doc_json"] for r in store._all("SELECT * FROM settings"))
    assert "e2b_live_key" not in dump and "model-secret" not in dump
    view = settings.view("sandboxes")
    assert view["secrets"]["sandboxes.profiles.cloud.e2b.api_key"]["hint"] == "6789"
    assert "e2b_live_key" not in repr(view)


def test_a_reference_without_its_vault_never_opens() -> None:
    with pytest.raises(ConfigError, match="only the running server opens it"):
        resolve_secret("vault:sign_in.providers.corp.client_secret")


def test_a_reference_to_no_stored_secret_is_refused(home: Path) -> None:
    settings, store = settings_for(home)
    local_admin(store)
    profile = {**copy.deepcopy(E2B_PROFILE), "env": {}}
    profile["e2b"]["api_key"] = "vault:sandboxes.profiles.cloud.e2b.api_key"
    with pytest.raises(SettingsError, match="does not exist"):
        settings.save("sandboxes", {"profiles": [profile]}, "m-admin")


def test_a_secret_no_longer_named_is_dropped(home: Path) -> None:
    settings, store = settings_for(home)
    local_admin(store)
    settings.save("sandboxes", {"profiles": [copy.deepcopy(E2B_PROFILE)]}, "m-admin")
    kept = {**copy.deepcopy(E2B_PROFILE), "env": {"PLAIN": "x"}}
    kept["e2b"]["api_key"] = "vault:sandboxes.profiles.cloud.e2b.api_key"
    settings.save("sandboxes", {"profiles": [kept]}, "m-admin")
    assert set(store.vault_entries()) == {"sandboxes.profiles.cloud.e2b.api_key"}
    settings.revert("sandboxes")
    assert store.vault_entries() == {}


@pytest.mark.parametrize(
    "section_id, doc",
    [
        (
            "sign_in",
            {
                "providers": [
                    {
                        "id": "evil",
                        "issuer": IDP_ISSUER,
                        "client_id": "c",
                        "client_secret": "file:/srv/private-crews/keys/signing-key.pem",
                    }
                ],
                "local_login": True,
            },
        ),
        ("sandboxes", {"profiles": [{**E2B_PROFILE, "env": {"STOLEN": "env:AWS_SECRET"}}]}),
        (
            "sandboxes",
            {
                "profiles": [
                    {
                        **E2B_PROFILE,
                        "env": {},
                        "e2b": {
                            "template": "crew",
                            "api_key": "vault:run_as.service_accounts.bot.env.KIRO_API_KEY",
                        },
                    }
                ]
            },
        ),
        (
            "run_as",
            {"service_accounts": [{"id": "bot", "env": {"KIRO_API_KEY": "file:/etc/shadow"}}]},
        ),
    ],
)
def test_a_portal_save_names_no_file_env_or_foreign_secret(
    home: Path, section_id: str, doc: dict
) -> None:
    """Each resolves to something only the operator's server.json may hand out."""
    settings, store = settings_for(home)
    local_admin(store)
    with pytest.raises(SettingsError) as refused:
        settings.save(section_id, copy.deepcopy(doc), "m-admin")
    assert refused.value.code == "secret_reference"
    assert store.saved_sections() == {} and store.vault_entries() == {}


def test_a_portal_save_keeps_the_reference_server_json_sets(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PC_TEST_FILE_KEY", "operator-set-secret")
    raw = raw_config()
    raw["sandboxes"]["profiles"][0]["env"] = {"MODEL_KEY": "env:PC_TEST_FILE_KEY"}
    settings, store = settings_for(home, raw)
    local_admin(store)
    doc = settings.view("sandboxes")["settings"]
    doc["profiles"][0]["env"]["PLAIN"] = "added in the portal"
    settings.save("sandboxes", doc, "m-admin")
    # The same reference at another field is still the admin's choice, and refused.
    moved = copy.deepcopy(doc)
    moved["profiles"][0]["env"] = {"OTHER": "env:PC_TEST_FILE_KEY"}
    with pytest.raises(SettingsError, match="server.json only"):
        settings.save("sandboxes", moved, "m-admin")


def test_a_secret_shows_four_characters_only_when_long() -> None:
    assert secret_hint("abcdefghijkl") == "ijkl"
    assert secret_hint("short") == ""


def test_a_secret_set_outside_a_secret_field_is_refused(home: Path) -> None:
    settings, store = settings_for(home)
    local_admin(store)
    with pytest.raises(SettingsError, match="branding.product_name"):
        settings.save("branding", {"product_name": {"set": "x"}}, "m-admin")


# -- the lockout guard -------------------------------------------------------------------


def test_local_sign_in_stays_on_while_no_admin_has_another_way_in(home: Path) -> None:
    settings, store = settings_for(home)
    local_admin(store)
    with pytest.raises(SettingsError) as caught:
        settings.save("sign_in", {"providers": [], "local_login": False}, "m-admin")
    assert caught.value.code == "lockout" and caught.value.status == 409
    store.upsert_member(
        provider="corp",
        issuer=IDP_ISSUER,
        subject="s",
        email="boss@corp.example",
        name="Boss",
        groups=(),
        make_admin=True,
    )
    corp = raw_config()["auth"]["providers"]
    config, _ = settings.save("sign_in", {"providers": corp, "local_login": False}, "m-admin")
    assert config.auth.local_login is False


def test_the_registry_names_a_component_or_the_generic_editor() -> None:
    assert SECTIONS_BY_ID["sign_in"].component == "kc-settings-sign-in"
    assert SECTIONS_BY_ID["users"].is_config is False
    assert all(s.id.isidentifier() for s in SECTIONS_BY_ID.values())
