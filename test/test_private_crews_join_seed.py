"""What ``kirocrew private-crews join`` seeds from the server: branding and embedding.

The server is a fake ``fetch`` answering ``/api/v1/info`` and the logo (one test
reads a real loopback listener through ``http_get``). Each test runs ``join.main``
with a recording ``exec_`` and reads back the ``config.json`` it wrote and the
white-label asset store, so what the Crew would serve is what is asserted.
"""

from __future__ import annotations

import json
import secrets
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Optional

import pytest

from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.private_crews.sandboxes import join, join_seed
from kiro_crew.private_crews.sandboxes.base import (
    ENV_EMBED_ORIGINS,
    ENV_HOME,
    ENV_KEY,
    ENV_KIND,
    ENV_RUN_AS,
    ENV_URL,
)
from kiro_crew.white_label import assets

SERVER = "https://crews.example.com"
CONSOLE = "https://console.example.com"
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
OTHER_PNG = b"\x89PNG\r\n\x1a\n" + b"\x01" * 64
INFO: dict[str, Any] = {
    "api_version": 1,
    "product_name": "Acme Agent",
    "accent_color": "#AA0011",
    "logo_url": "/static/acme.png",
    "short_name": "Acme",
    "brand_accent": False,
    "lock_theme": True,
    "hidden_surfaces": ["apps"],
    "support_url": "https://help.acme.example/kb",
    "show_powered_by": False,
}


class FakeServer:
    def __init__(self, info: Optional[dict[str, Any]] = None, logo: bytes = PNG) -> None:
        self.info = dict(INFO if info is None else info)
        self.files = {SERVER + "/static/acme.png": logo}
        self.asked: list[tuple[str, int]] = []
        self.down = False

    def __call__(self, url: str, limit: int) -> bytes:
        self.asked.append((url, limit))
        if self.down:
            raise OSError("connection refused")
        if url == SERVER + join_seed.INFO_PATH:
            return json.dumps(self.info).encode()
        if url in self.files:
            return self.files[url]
        raise OSError("404")


def _environ(home: Path, **extra: str) -> dict[str, str]:
    return {
        ENV_URL: SERVER,
        ENV_KEY: "pck_" + secrets.token_urlsafe(32),
        ENV_KIND: "personal",
        ENV_HOME: str(home),
        ENV_RUN_AS: "owner:m-a",
        "PATH": "/usr/bin:/bin",
        **extra,
    }


def _join(monkeypatch: pytest.MonkeyPatch, home: Path, server: FakeServer, **extra: str) -> dict:
    monkeypatch.setenv(ENV_HOME, str(home))
    monkeypatch.delenv(ENV_KEY, raising=False)
    code = join.main([], environ=_environ(home, **extra), exec_=lambda a, e: 0, fetch=server)
    assert code == 0
    return json.loads((home / "config.json").read_text(encoding="utf-8"))


def test_join_seeds_the_organizations_branding_as_managed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    home = tmp_path / "crew"
    doc = _join(monkeypatch, home, FakeServer())
    section = doc["dashboard"]["white_label"]
    assert section["product_name"] == "Acme Agent"
    assert section["theme_color"] == "#aa0011"
    assert section["short_name"] == "Acme" and section["lock_theme"] is True
    assert section["hidden_surfaces"] == ["apps"] and section["show_powered_by"] is False
    assert section["support_url"] == "https://help.acme.example/kb"
    assert section["brand_accent"] is False
    assert set(section["managed_fields"]) == {
        "product_name",
        "theme_color",
        "short_name",
        "brand_accent",
        "lock_theme",
        "hidden_surfaces",
        "support_url",
        "show_powered_by",
        "logo",
    }
    stored = assets.read_asset("logo", section["logo"])
    assert stored is not None and stored[1] == PNG
    # The relay settings still land in the same write.
    assert doc["tunnel"]["relay_enabled"] is True
    loaded = KiroCrewConfig.load().dashboard.white_label
    assert loaded.product_name == "Acme Agent" and loaded.managed_fields


def test_a_rename_and_a_new_logo_reach_the_crew_at_its_next_start(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    home = tmp_path / "crew"
    server = FakeServer()
    first = _join(monkeypatch, home, server)["dashboard"]["white_label"]["logo"]
    server.info["product_name"] = "Acme Cloud"
    server.files[SERVER + "/static/acme.png"] = OTHER_PNG
    section = _join(monkeypatch, home, server)["dashboard"]["white_label"]
    assert section["product_name"] == "Acme Cloud"
    assert section["logo"] != first
    assert sorted(p.name for p in assets.asset_dir().iterdir()) == [section["logo"]]


def test_the_stock_name_and_no_logo_clear_the_crews_branding(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    home = tmp_path / "crew"
    server = FakeServer()
    _join(monkeypatch, home, server)
    server.info.update(product_name="Kiro Crew", logo_url=None, accent_color=None)
    section = _join(monkeypatch, home, server)["dashboard"]["white_label"]
    assert (section["product_name"], section["logo"], section["theme_color"]) == ("", "", "")
    assert "logo" in section["managed_fields"]
    assert not list(assets.asset_dir().iterdir())


def test_an_unreachable_server_leaves_the_crews_branding_alone(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    home = tmp_path / "crew"
    server = FakeServer()
    _join(monkeypatch, home, server)
    server.down = True
    section = _join(monkeypatch, home, server)["dashboard"]["white_label"]
    assert section["product_name"] == "Acme Agent" and section["managed_fields"]


@pytest.mark.parametrize(
    "logo",
    [b"<svg xmlns='http://www.w3.org/2000/svg'><script/></svg>", b"GIF89a....", b""],
)
def test_a_refused_logo_keeps_what_the_crew_has(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, logo: bytes
) -> None:
    home = tmp_path / "crew"
    server = FakeServer()
    first = _join(monkeypatch, home, server)["dashboard"]["white_label"]["logo"]
    server.files[SERVER + "/static/acme.png"] = logo
    section = _join(monkeypatch, home, server)["dashboard"]["white_label"]
    assert section["logo"] == first and "logo" in section["managed_fields"]


def test_the_logo_is_fetched_with_the_asset_cap(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    server = FakeServer()
    _join(monkeypatch, tmp_path / "crew", server)
    assert (SERVER + "/static/acme.png", assets.MAX_ASSET_BYTES) in server.asked
    assert (SERVER + "/api/v1/info", join_seed.INFO_MAX_BYTES) in server.asked


@pytest.mark.parametrize(
    "logo_url, fetched",
    [
        ("https://cdn.acme.example/l.png", "https://cdn.acme.example/l.png"),
        ("/l.png", SERVER + "/l.png"),
        ("//evil.example.com/l.png", None),
        ("http://cdn.acme.example/l.png", None),
        ("javascript:alert(1)", None),
        ("https://user@cdn.acme.example/l.png", None),
    ],
)
def test_only_an_https_or_same_server_logo_is_fetched(
    logo_url: str, fetched: Optional[str]
) -> None:
    seed = join_seed.branding_from_info({"logo_url": logo_url}, SERVER)
    if fetched is None:
        assert "logo" not in seed.managed
    else:
        assert seed.logo_url == fetched and "logo" in seed.managed


def test_a_value_the_crew_refuses_is_skipped_and_stays_the_owners() -> None:
    seed = join_seed.branding_from_info(
        {"product_name": "x" * 64, "support_url": "http://x.example", "short_name": "Acme"},
        SERVER,
    )
    assert seed.fields["short_name"] == "Acme"
    assert "product_name" not in seed.fields and "support_url" not in seed.fields
    assert "product_name" not in seed.managed and "support_url" not in seed.managed


def test_a_field_left_out_or_null_is_managed_as_the_stock_value() -> None:
    seed = join_seed.branding_from_info(
        {"product_name": "Acme", "accent_color": None, "logo_url": None}, SERVER
    )
    assert seed.fields == {
        "product_name": "Acme",
        "theme_color": "",
        "short_name": "",
        "brand_accent": True,
        "lock_theme": False,
        "hidden_surfaces": [],
        "support_url": "",
        "show_powered_by": True,
    }
    assert sorted(seed.managed) == sorted([*seed.fields, "logo"])
    assert seed.logo_url == ""


# -- embedding -----------------------------------------------------------------------------


def test_join_seeds_the_consoles_the_launch_allows(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    home = tmp_path / "crew"
    doc = _join(
        monkeypatch,
        home,
        FakeServer(),
        **{ENV_EMBED_ORIGINS: f"HTTPS://Console.Example.com https://*.bad.example {CONSOLE}"},
    )
    assert doc["dashboard"]["embedding"] == {"enabled": True, "allowed_origins": [CONSOLE]}
    loaded = KiroCrewConfig.load().dashboard.embedding
    assert loaded.enabled is True and loaded.allowed_origins == [CONSOLE]


def test_no_consoles_turns_embedding_off_whether_empty_or_unset(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    home = tmp_path / "crew"
    _join(monkeypatch, home, FakeServer(), **{ENV_EMBED_ORIGINS: CONSOLE})
    doc = _join(monkeypatch, home, FakeServer(), **{ENV_EMBED_ORIGINS: ""})
    assert doc["dashboard"]["embedding"] == {"enabled": False, "allowed_origins": []}
    doc["dashboard"]["embedding"] = {"enabled": True, "allowed_origins": [CONSOLE]}
    (home / "config.json").write_text(json.dumps(doc), encoding="utf-8")
    doc = _join(monkeypatch, home, FakeServer())
    assert doc["dashboard"]["embedding"] == {"enabled": False, "allowed_origins": []}


# -- the fetch -----------------------------------------------------------------------------


class _Handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:  # noqa: N802 - stdlib name
        if self.path == "/big":
            body = b"x" * 100
        elif self.path == "/moved":
            self.send_response(302)
            self.send_header("Location", "/big")
            self.end_headers()
            return
        else:
            body = b'{"product_name": "Acme"}'
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args: Any) -> None:
        return


def test_http_get_reads_bounded_and_follows_no_redirect() -> None:
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{httpd.server_address[1]}"
    try:
        assert json.loads(join_seed.http_get(base + "/info", 1024)) == {"product_name": "Acme"}
        with pytest.raises(ValueError):
            join_seed.http_get(base + "/big", 10)
        with pytest.raises(OSError):
            join_seed.http_get(base + "/moved", 1024)
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=10)
