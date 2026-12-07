"""``kirocrew embed``: host keys on the store, and a mint through the gateway.

Spec: ``docs/system-specs/modules/embedding.md`` (CLI).
"""

from __future__ import annotations

import io
import json
import sys
import urllib.error

import pytest

from kiro_crew.embedding import hosts


@pytest.fixture(autouse=True)
def _home(tmp_path, monkeypatch):
    monkeypatch.setattr("kiro_crew.config.loader.config_dir", lambda: tmp_path)
    monkeypatch.setenv("KIROCREW_PROJECT_DIR", str(tmp_path))
    return tmp_path


def _run(monkeypatch, capsys, *argv: str) -> tuple[int, str, str]:
    monkeypatch.setattr(sys, "argv", ["kirocrew", "embed", *argv])
    from kiro_crew.cli import main

    with pytest.raises(SystemExit) as info:
        main()
    out = capsys.readouterr()
    return int(info.value.code or 0), out.out, out.err


def test_hosts_add_list_remove(monkeypatch, capsys) -> None:
    code, out, _ = _run(
        monkeypatch,
        capsys,
        "hosts",
        "add",
        "--name",
        "Acme",
        "--origin",
        "https://a.test",
        "--json",
    )
    assert code == 0
    added = json.loads(out)
    assert added["key"].startswith("kce_")
    code, out, _ = _run(monkeypatch, capsys, "hosts", "list", "--json")
    listed = json.loads(out)["hosts"]
    assert [h["id"] for h in listed] == [added["host"]["id"]]
    assert added["key"] not in out
    code, out, _ = _run(monkeypatch, capsys, "hosts", "list")
    assert added["host"]["id"] in out and added["key"] not in out
    code, out, _ = _run(monkeypatch, capsys, "hosts", "remove", added["host"]["id"])
    assert code == 0 and hosts.list_hosts() == []
    code, _, err = _run(monkeypatch, capsys, "hosts", "remove", added["host"]["id"])
    assert code == 1 and "No host" in err


def test_hosts_add_refuses_a_bad_origin(monkeypatch, capsys) -> None:
    code, _, err = _run(
        monkeypatch, capsys, "hosts", "add", "--name", "Acme", "--origin", "http://a.test"
    )
    assert code == 1 and "https" in err
    assert hosts.list_hosts() == []


class _Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _fake_gateway(monkeypatch, answer: dict | Exception):
    import kiro_crew.cli_server as server

    sent: list = []

    def urlopen(req, port, timeout, *, operation, **_kw):
        sent.append(req)
        if req.full_url.endswith("kind=session"):
            return _Resp(json.dumps({"token": "SESSION"}).encode())
        if isinstance(answer, Exception):
            raise answer
        return _Resp(json.dumps(answer).encode())

    monkeypatch.setattr(server, "_owner_verified_secret_urlopen", urlopen)
    monkeypatch.setattr("kiro_crew.config.loader.read_local_secret", lambda *a, **k: "secret")
    monkeypatch.setattr("kiro_crew.port_resolution.resolve_client_port", lambda p: 5476)
    return sent


def test_token_mints_through_the_gateway_as_the_owner(monkeypatch, capsys) -> None:
    sent = _fake_gateway(
        monkeypatch, {"token": "T", "expires_at": 1, "embed_url": "https://crew/embed/chat?token=T"}
    )
    code, out, _ = _run(
        monkeypatch,
        capsys,
        "token",
        "--origin",
        "https://a.test",
        "--component",
        "chat",
        "--ttl",
        "600",
    )
    assert code == 0
    assert out.strip() == "https://crew/embed/chat?token=T"
    session_req, mint_req = sent
    assert session_req.get_header("X-local-secret") == "secret"
    assert mint_req.full_url.endswith("/api/embed/tokens")
    assert mint_req.get_header("Cookie") == "mc_token_5476=SESSION"
    assert mint_req.get_header("X-local-secret") is None
    assert json.loads(mint_req.data) == {
        "origin": "https://a.test",
        "components": ["chat"],
        "ttl_seconds": 600,
    }


def test_token_reports_the_gateways_refusal(monkeypatch, capsys) -> None:
    body = json.dumps({"error": "origin_not_allowed", "message": "nope", "field": "origin"})
    refusal = urllib.error.HTTPError(
        "http://x/api/embed/tokens", 403, "Forbidden", {}, io.BytesIO(body.encode())
    )
    _fake_gateway(monkeypatch, refusal)
    code, _, err = _run(monkeypatch, capsys, "token", "--origin", "https://a.test")
    assert code == 1
    assert "nope (origin)" in err


def test_token_without_a_gateway(monkeypatch, capsys) -> None:
    monkeypatch.setattr("kiro_crew.config.loader.read_local_secret", lambda *a, **k: "")
    monkeypatch.setattr("kiro_crew.port_resolution.resolve_client_port", lambda p: 5476)
    code, _, err = _run(monkeypatch, capsys, "token", "--origin", "https://a.test")
    assert code == 1 and "Gateway not running" in err
