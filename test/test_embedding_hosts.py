"""The host-key store: keys shown once, hashed at rest, verified in constant time,
and a store that cannot be read is never treated as empty.

Spec: ``docs/system-specs/modules/embedding.md`` (Host keys).
"""

from __future__ import annotations

import json
import os
import sys

import pytest

from kiro_crew.embedding import hosts


@pytest.fixture(autouse=True)
def _home(tmp_path, monkeypatch):
    monkeypatch.setattr("kiro_crew.config.loader.config_dir", lambda: tmp_path)
    return tmp_path


def test_a_host_is_added_with_a_key_shown_once(_home) -> None:
    record, key = hosts.add_host("Acme console", ["https://console.acme.test"], now=1000)
    assert key.startswith(f"kce_{record.id}_")
    assert record.name == "Acme console"
    assert record.origins == ("https://console.acme.test",)
    assert record.created_at == 1000 and record.last_used_at is None
    assert record.key_prefix == key[: len(f"kce_{record.id}_") + 4]
    stored = (_home / "embedding" / "hosts.json").read_text(encoding="utf-8")
    assert key not in stored
    assert key[len(f"kce_{record.id}_") :] not in stored
    assert "key_hash" in stored
    assert "key_hash" not in record.public() and "key" not in record.public()


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX file modes")
def test_the_store_is_owner_only(_home) -> None:
    hosts.add_host("Acme", ["https://console.acme.test"])
    assert os.stat(_home / "embedding").st_mode & 0o077 == 0
    assert os.stat(_home / "embedding" / "hosts.json").st_mode & 0o077 == 0


def test_a_key_verifies_and_a_wrong_one_does_not() -> None:
    record, key = hosts.add_host("Acme", ["https://console.acme.test"], now=1000)
    found = hosts.verify_key(key, now=2000)
    assert found is not None and found.id == record.id
    assert hosts.verify_key(key[:-1] + ("A" if key[-1] != "A" else "B"), now=2000) is None
    assert hosts.verify_key("kce_" + "0" * 12 + "_" + "x" * 43, now=2000) is None
    assert hosts.verify_key("not-a-key") is None
    assert hosts.verify_key("") is None


def test_last_use_is_stamped_at_most_once_a_minute() -> None:
    record, key = hosts.add_host("Acme", ["https://console.acme.test"], now=1000)
    hosts.verify_key(key, now=2000)
    assert hosts.get_host(record.id).last_used_at == 2000
    hosts.verify_key(key, now=2000 + hosts.LAST_USED_RESOLUTION_SECS - 1)
    assert hosts.get_host(record.id).last_used_at == 2000
    hosts.verify_key(key, now=2000 + hosts.LAST_USED_RESOLUTION_SECS)
    assert hosts.get_host(record.id).last_used_at == 2000 + hosts.LAST_USED_RESOLUTION_SECS


def test_removing_a_host_ends_its_key() -> None:
    record, key = hosts.add_host("Acme", ["https://console.acme.test"])
    other, other_key = hosts.add_host("Beta", ["https://beta.test"])
    assert hosts.remove_host(record.id) is True
    assert hosts.remove_host(record.id) is False
    assert hosts.verify_key(key) is None
    assert hosts.verify_key(other_key) is not None
    assert [h.id for h in hosts.list_hosts()] == [other.id]


@pytest.mark.parametrize(
    ("name", "origins", "field"),
    [
        ("", ["https://a.test"], "name"),
        ("x" * 65, ["https://a.test"], "name"),
        ("bad\nname", ["https://a.test"], "name"),
        (7, ["https://a.test"], "name"),
        ("ok", [], "origins"),
        ("ok", ["http://a.test"], "origins"),
        ("ok", "https://a.test", "origins"),
    ],
)
def test_a_bad_host_is_refused_and_names_the_field(name, origins, field) -> None:
    with pytest.raises(hosts.HostValidationError) as info:
        hosts.add_host(name, origins)
    assert info.value.field == field
    assert hosts.list_hosts() == []


def test_the_host_count_is_bounded(monkeypatch) -> None:
    monkeypatch.setattr(hosts, "MAX_HOSTS", 2)
    hosts.add_host("a", ["https://a.test"])
    hosts.add_host("b", ["https://b.test"])
    with pytest.raises(hosts.HostValidationError):
        hosts.add_host("c", ["https://c.test"])


@pytest.mark.parametrize("content", ["{not json", '{"hosts": "x"}', "[]", '{"hosts": [1]}'])
def test_an_unreadable_store_fails_closed_and_is_never_overwritten(_home, content) -> None:
    _, key = hosts.add_host("Acme", ["https://console.acme.test"])
    path = _home / "embedding" / "hosts.json"
    path.write_text(content, encoding="utf-8")
    assert hosts.verify_key(key) is None
    with pytest.raises(hosts.HostStoreUnreadable):
        hosts.list_hosts()
    with pytest.raises(hosts.HostStoreUnreadable):
        hosts.add_host("Beta", ["https://beta.test"])
    with pytest.raises(hosts.HostStoreUnreadable):
        hosts.remove_host("whatever0000")
    assert path.read_text(encoding="utf-8") == content


def test_a_malformed_record_is_skipped_not_trusted(_home) -> None:
    record, key = hosts.add_host("Acme", ["https://console.acme.test"])
    path = _home / "embedding" / "hosts.json"
    doc = json.loads(path.read_text(encoding="utf-8"))
    doc["hosts"].append({"id": "../../etc", "key_hash": "x", "origins": []})
    path.write_text(json.dumps(doc), encoding="utf-8")
    assert [h.id for h in hosts.list_hosts()] == [record.id]
    assert hosts.verify_key(key) is not None


def test_the_leaf_is_a_hidden_credential_store() -> None:
    from kiro_crew import sandbox_leaves, sandbox_precreate, security

    assert hosts.EMBEDDING_DIR_LEAF in sandbox_leaves._CREW_HIDDEN_LEAVES
    assert hosts.EMBEDDING_DIR_LEAF in sandbox_precreate._CREW_PRECREATE_HIDDEN_DIR_LEAVES
    assert any(entry.endswith("/embedding") for entry in security.sensitive_home_dirs())
