"""``kirocrew private-crews``: init, the admin helpers and the delegated verbs."""

from __future__ import annotations

import argparse
import json
import sys
import types
from pathlib import Path

import pytest

from kiro_crew import cli_private_crews
from kiro_crew.cli_parser_private_crews import register_private_crews_parser
from kiro_crew.private_crews.config import CONFIG_FILE, load_config
from kiro_crew.private_crews.store import Store
from kiro_crew.private_crews.tokens import KEY_DIR, KEY_FILE, Signer


def parse(*argv: str) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="kirocrew")
    sub = parser.add_subparsers(dest="command")
    register_private_crews_parser(sub)
    return parser.parse_args(["private-crews", *argv])


def run(*argv: str) -> int:
    return cli_private_crews.run(parse(*argv))


def test_init_dev_writes_a_config_the_server_accepts(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    home = tmp_path / "server"
    assert run("init", "--dev", "--home", str(home), "--admin", "Me@Corp.Example") == 0
    config = load_config(home)
    assert config.public_url == "http://localhost:8443"
    assert config.listen_host == "127.0.0.1"
    assert config.auth.dev_login and config.auth.admins == ("me@corp.example",)
    assert config.default_profile == "local"
    assert config.profile("local").settings["isolation"] == "process"
    assert (home / KEY_DIR / KEY_FILE).is_file()
    out = capsys.readouterr().out
    assert "kirocrew private-crews serve --home" in out and "Developer sign-in is on" in out


def test_init_writes_an_organization_config(tmp_path: Path) -> None:
    home = tmp_path / "server"
    code = run(
        "init",
        "--home",
        str(home),
        "--public-url",
        "https://crews.example.com",
        "--crew-domain",
        "run.example.com",
        "--issuer",
        "https://login.example.com/",
        "--client-id",
        "abc",
        "--client-secret",
        "env:CREWS_OIDC_SECRET",
        "--allowed-domain",
        "Example.com",
        "--port",
        "9443",
    )
    assert code == 0
    config = load_config(home)
    assert config.crew_domain == "run.example.com" and config.listen_port == 9443
    provider = config.auth.providers[0]
    assert provider.issuer == "https://login.example.com"
    assert provider.client_secret == "env:CREWS_OIDC_SECRET"
    assert provider.allowed_domains == ("example.com",)
    assert not config.auth.dev_login and config.profiles == ()


def test_init_never_overwrites_without_force(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    home = tmp_path / "server"
    assert run("init", "--dev", "--home", str(home)) == 0
    before = (home / CONFIG_FILE).read_text(encoding="utf-8")
    assert run("init", "--dev", "--home", str(home), "--port", "9000") == 1
    assert "--force" in capsys.readouterr().err
    assert (home / CONFIG_FILE).read_text(encoding="utf-8") == before
    assert run("init", "--dev", "--home", str(home), "--port", "9000", "--force") == 0
    assert load_config(home).listen_port == 9000


@pytest.mark.parametrize(
    "argv, message",
    [
        (
            ["--public-url", "https://crews.example.com", "--issuer", "https://login.example.com"],
            "--client-id",
        ),
        (
            [
                "--public-url",
                "https://crews.example.com",
                "--issuer",
                "https://login.example.com",
                "--client-id",
                "abc",
                "--client-secret",
                "plaintext-secret",
            ],
            "never the secret",
        ),
        (["--dev", "--public-url", "https://crews.example.com"], "dev_login"),
    ],
)
def test_init_refuses_a_config_the_server_would_refuse(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], argv: list[str], message: str
) -> None:
    home = tmp_path / "server"
    assert run("init", "--home", str(home), *argv) == 2
    assert message in capsys.readouterr().err
    assert not (home / CONFIG_FILE).exists()


def test_serve_without_a_config_says_to_init(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert run("serve", "--home", str(tmp_path / "none")) == 2
    assert "private-crews init" in capsys.readouterr().err


def test_registration_token_prints_the_runner_command(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    home = tmp_path / "server"
    run("init", "--dev", "--home", str(home))
    capsys.readouterr()
    code = run("admin", "registration-token", "--home", str(home), "--label", "GPU", "--hours", "2")
    assert code == 0
    out = capsys.readouterr().out
    line = next(x.strip() for x in out.splitlines() if "private-crews runner" in x)
    token = line.split(" --token ", 1)[1].split(" ", 1)[0]
    assert line == (
        f"kirocrew private-crews runner --server http://localhost:8443 --token {token}"
        " --labels gpu"
    )
    store = Store.open(home)
    try:
        runner, _secret = store.register_runner(token, name="r", labels=(), capacity=1, info={})
    finally:
        store.close()
    assert runner.labels == ("gpu",)
    assert run("admin", "registration-token", "--home", str(home), "--hours", "999") == 2
    assert run("admin", "registration-token", "--home", str(home), "--label", "a b") == 2


def test_promote_needs_one_signed_in_member(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    home = tmp_path / "server"
    run("init", "--dev", "--home", str(home))
    assert run("admin", "promote", "--home", str(home), "ada@corp.example") == 1
    assert "sign in once" in capsys.readouterr().err
    store = Store.open(home)
    try:
        # An email nobody verified is a label: promoting by it could make whoever
        # claimed the address an admin.
        store.upsert_member(
            provider="corp",
            issuer="x",
            subject="mallory",
            email="ada@corp.example",
            email_verified=False,
            name="Ada",
            groups=(),
            make_admin=False,
        )
    finally:
        store.close()
    assert run("admin", "promote", "--home", str(home), "ada@corp.example") == 1
    store = Store.open(home)
    try:
        member = store.upsert_member(
            provider="dev",
            issuer="x",
            subject="ada",
            email="ada@corp.example",
            email_verified=True,
            name="Ada",
            groups=(),
            make_admin=False,
        )
    finally:
        store.close()
    assert run("admin", "promote", "--home", str(home), "Ada@Corp.Example") == 0
    store = Store.open(home)
    try:
        promoted = store.member(member.id)
        audited = [e.action for e in store.audit_entries()]
    finally:
        store.close()
    assert promoted is not None and promoted.is_admin
    assert "member.role" in audited


def test_rotate_keys_keeps_the_old_key_published(tmp_path: Path) -> None:
    home = tmp_path / "server"
    run("init", "--dev", "--home", str(home))
    before = Signer.load_or_create(home, "http://localhost:8443", "private")
    assert run("admin", "rotate-keys", "--home", str(home)) == 0
    after = Signer.load_or_create(home, "http://localhost:8443", "private")
    assert after.kid != before.kid
    assert {k["kid"] for k in after.key_set()["keys"]} == {before.kid, after.kid}


def test_runner_and_join_pass_the_rest_of_the_line_through(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[str, list[str]]] = []
    for verb, module in (
        ("runner", cli_private_crews.RUNNER_MODULE),
        ("join", cli_private_crews.JOIN_MODULE),
    ):
        fake = types.ModuleType(module)

        def main(argv: list[str], _verb: str = verb) -> int:
            calls.append((_verb, argv))
            return 7

        fake.main = main  # type: ignore[attr-defined]
        monkeypatch.setitem(sys.modules, module, fake)
    assert run("runner", "--server", "https://crews.example.com", "--token", "pcreg_x") == 7
    assert run("join", "--help") == 7
    assert calls == [
        ("runner", ["--server", "https://crews.example.com", "--token", "pcreg_x"]),
        ("join", ["--help"]),
    ]


def test_a_missing_delegate_is_a_clear_error(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli_private_crews.delegate("kiro_crew.private_crews.no_such_module", []) == 2
    assert "no_such_module" in capsys.readouterr().err


def test_init_config_is_plain_json_with_no_secret(tmp_path: Path) -> None:
    home = tmp_path / "server"
    run("init", "--dev", "--home", str(home))
    raw = json.loads((home / CONFIG_FILE).read_text(encoding="utf-8"))
    assert raw["version"] == 1 and raw["auth"]["dev_login"] is True
    assert "client_secret" not in json.dumps(raw)


def test_init_can_add_a_saml_provider_by_metadata_url(tmp_path: Path) -> None:
    pytest.importorskip("signxml")
    home = tmp_path / "server"
    code = run(
        "init",
        "--home",
        str(home),
        "--public-url",
        "https://crews.example.com",
        "--saml-metadata-url",
        "https://idp.example.com/app/metadata",
        "--saml-provider-id",
        "okta",
        "--allowed-domain",
        "example.com",
    )
    assert code == 0
    provider = load_config(home).auth.providers[0]
    assert provider.type == "saml" and provider.id == "okta"
    assert getattr(provider, "metadata_url") == "https://idp.example.com/app/metadata"
    assert provider.allowed_domains == ("example.com",)


def test_migrate_brings_a_servers_records_up_to_date(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    home = tmp_path / "server"
    run("init", "--dev", "--home", str(home))
    assert run("migrate", "--home", str(home)) == 0
    assert "up to date" in capsys.readouterr().out
    store = Store.open(home)
    try:
        assert store.live_replicas() == []
    finally:
        store.close()


def test_a_cluster_needs_a_postgresql_database(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    home = tmp_path / "server"
    run("init", "--dev", "--home", str(home))
    path = home / CONFIG_FILE
    raw = json.loads(path.read_text(encoding="utf-8"))
    raw["cluster"] = {
        "database_url": "env:PC_TEST_DATABASE_URL",
        "secret": "env:PC_TEST_CLUSTER_SECRET",
        "replica_url": "http://127.0.0.1:9000",
    }
    path.write_text(json.dumps(raw), encoding="utf-8")
    monkeypatch.setenv("PC_TEST_DATABASE_URL", "sqlite:///nope")
    monkeypatch.setenv("PC_TEST_CLUSTER_SECRET", "c" * 40)
    monkeypatch.delenv("KIROCREW_PRIVATE_CREWS_SECRET_KEY", raising=False)
    # Not a PostgreSQL URL: the records cannot be opened.
    assert run("migrate", "--home", str(home)) == 2
    assert "postgresql://" in capsys.readouterr().err
