"""``kirocrew private-crews join`` against the relay client's own setting checks.

The config ``join`` writes is read back and handed to the real
``RelaySettings.from_config(...).validate()`` under the lease host allow-list the
gateway's environment names, and the credential it names is read back through the
real ``read_lease_credential``, so a launch that would never lease fails here. The
gateway itself is never started: ``exec_`` is a recorder.
"""

from __future__ import annotations

import json
import secrets
import stat
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Optional

import pytest

from kiro_crew.private_crews.sandboxes import join, join_identity
from kiro_crew.private_crews.sandboxes.base import (
    ENV_HOME,
    ENV_KEY,
    ENV_KIND,
    ENV_LEASE_HOSTS,
    ENV_RUN_AS,
    ENV_SHARED_CREW_PREVIEW,
    ENV_URL,
)
from kiro_crew.relay_client import lease as lease_module
from kiro_crew.relay_client.lease import extra_lease_hosts, read_lease_credential
from kiro_crew.relay_client.provider import RelaySettings, RelaySettingsError

SERVER = "https://crews.example.com"


def _key() -> str:
    return "pck_" + secrets.token_urlsafe(32)


class Recorder:
    def __init__(self) -> None:
        self.calls: list[tuple[list[str], dict[str, str]]] = []

    def __call__(self, argv: list[str], env: dict[str, str]) -> int:
        self.calls.append((list(argv), dict(env)))
        return 0


def _environ(home: Path, key: str, *, kind: str = "team", url: str = SERVER) -> dict[str, str]:
    return {
        ENV_URL: url,
        ENV_KEY: key,
        ENV_KIND: kind,
        ENV_HOME: str(home),
        "PATH": "/usr/bin:/bin",
    }


def _run(
    monkeypatch: pytest.MonkeyPatch, environ: dict[str, str], argv: Optional[list[str]] = None
) -> tuple[int, Recorder]:
    # main() points the process at the Crew's data home; monkeypatch restores it.
    monkeypatch.setenv(ENV_HOME, environ.get(ENV_HOME, "/nonexistent"))
    monkeypatch.delenv(ENV_KEY, raising=False)
    recorder = Recorder()
    code = join.main(argv or [], environ=environ, exec_=recorder, fetch=_offline)
    return code, recorder


def _offline(url: str, limit: int) -> bytes:
    """No server answers: ``join`` keeps the Crew's own branding (test_private_crews_join_seed)."""
    raise OSError("offline")


def _settings(home: Path) -> RelaySettings:
    raw = json.loads((home / "config.json").read_text(encoding="utf-8"))
    return RelaySettings.from_config(SimpleNamespace(tunnel=SimpleNamespace(**raw["tunnel"])))


def test_a_team_launch_writes_settings_the_relay_client_accepts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    home = tmp_path / "crew"
    key = _key()
    code, recorder = _run(monkeypatch, _environ(home, key))
    assert code == 0
    [(argv, env)] = recorder.calls
    assert "gateway" in argv and key not in " ".join(argv)
    assert ENV_KEY not in env and key not in env.values()
    assert env[ENV_HOME] == str(home)
    assert env[ENV_LEASE_HOSTS] == "crews.example.com"
    assert env[ENV_SHARED_CREW_PREVIEW] == "1"

    raw = json.loads((home / "config.json").read_text(encoding="utf-8"))
    assert raw["tunnel"] == {
        "relay_enabled": True,
        "relay_lease_url": SERVER + "/cps",
        "relay_lease_credential": join.CREDENTIAL_REF,
        "relay_lease_token_type": "API_KEY",
    }
    assert raw["agent"]["sandbox"] == "auto"
    assert "sandbox_allow_unsandboxed_exec" not in raw["agent"]
    assert key not in (home / "config.json").read_text(encoding="utf-8")

    # The gateway's lease host allow-list is read from its environment at import.
    monkeypatch.setattr(lease_module, "_EXTRA_LEASE_HOSTS", extra_lease_hosts(env[ENV_LEASE_HOSTS]))
    settings = _settings(home)
    settings.validate()
    assert settings.enabled
    assert read_lease_credential(settings.lease_credential, home=home) == key

    out = capsys.readouterr()
    assert key not in out.out and key not in out.err


def test_without_the_lease_host_the_relay_client_refuses_the_server(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "crew"
    code, _ = _run(monkeypatch, _environ(home, _key()))
    assert code == 0
    monkeypatch.setattr(lease_module, "_EXTRA_LEASE_HOSTS", frozenset())
    with pytest.raises(RelaySettingsError):
        _settings(home).validate()


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX permission bits")
def test_the_key_is_kept_owner_only(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = tmp_path / "crew"
    key = _key()
    code, _ = _run(monkeypatch, _environ(home, key))
    assert code == 0
    # The data home is owner-only, and so is every vault file; the key is sealed.
    assert stat.S_IMODE(home.stat().st_mode) & 0o077 == 0
    files = [p for p in (home / ".vault").rglob("*") if p.is_file()]
    assert files
    for path in files:
        assert stat.S_IMODE(path.stat().st_mode) & 0o077 == 0, path.name
        assert key.encode("ascii") not in path.read_bytes()


def test_a_personal_launch_has_no_shared_crew_preview(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "crew"
    code, recorder = _run(monkeypatch, _environ(home, _key(), kind="personal"))
    assert code == 0
    [(_argv, env)] = recorder.calls
    assert ENV_SHARED_CREW_PREVIEW not in env


def test_a_loopback_server_needs_no_lease_host(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "crew"
    code, recorder = _run(monkeypatch, _environ(home, _key(), url="http://127.0.0.1:8470"))
    assert code == 0
    [(_argv, env)] = recorder.calls
    assert ENV_LEASE_HOSTS not in env
    monkeypatch.setattr(lease_module, "_EXTRA_LEASE_HOSTS", frozenset())
    _settings(home).validate()


def test_a_restart_keeps_the_existing_config_and_takes_the_new_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "crew"
    home.mkdir()
    (home / "config.json").write_text(
        json.dumps({"agent": {"sandbox": "strict"}, "tunnel": {"relay_enabled": False}}),
        encoding="utf-8",
    )
    first, second = _key(), _key()
    assert _run(monkeypatch, _environ(home, first))[0] == 0
    assert _run(monkeypatch, _environ(home, second))[0] == 0
    raw = json.loads((home / "config.json").read_text(encoding="utf-8"))
    assert raw["agent"] == {"sandbox": "strict"}
    assert raw["tunnel"]["relay_enabled"] is True
    assert read_lease_credential(join.CREDENTIAL_REF, home=home) == second


@pytest.mark.parametrize(
    "change, needle",
    [
        ({ENV_URL: "http://crews.example.com"}, ENV_URL),
        ({ENV_URL: SERVER + "/portal"}, ENV_URL),
        ({ENV_URL: ""}, ENV_URL),
        ({ENV_KEY: "not-a-key"}, ENV_KEY),
        ({ENV_KIND: "shared"}, ENV_KIND),
        ({ENV_HOME: "relative/home"}, ENV_HOME),
    ],
)
def test_a_bad_launch_environment_is_refused_without_the_key(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    change: dict[str, Any],
    needle: str,
) -> None:
    home = tmp_path / "crew"
    key = _key()
    environ = {**_environ(home, key), **change}
    code, recorder = _run(monkeypatch, environ)
    assert code == join.EXIT_USAGE
    assert recorder.calls == []
    assert not (home / "config.json").exists()
    out = capsys.readouterr()
    assert needle in out.err
    assert key not in out.out and key not in out.err


def test_gateway_args_pass_through(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    code, recorder = _run(
        monkeypatch, _environ(tmp_path / "crew", _key()), ["--", "--port", "8470"]
    )
    assert code == 0
    [(argv, _env)] = recorder.calls
    assert argv[-2:] == ["--port", "8470"]


# -- the identity the Crew runs on --------------------------------------------------------


class SignOut:
    def __init__(self, had: bool = True, error: Optional[Exception] = None) -> None:
        self.calls = 0
        self.had = had
        self.error = error

    def __call__(self) -> bool:
        self.calls += 1
        if self.error is not None:
            raise self.error
        return self.had


def _join(
    monkeypatch: pytest.MonkeyPatch, environ: dict[str, str], sign_out: SignOut
) -> tuple[int, Recorder]:
    monkeypatch.setenv(ENV_HOME, environ[ENV_HOME])
    monkeypatch.delenv(ENV_KEY, raising=False)
    recorder = Recorder()
    code = join.main([], environ=environ, exec_=recorder, fetch=_offline, sign_out=sign_out)
    return code, recorder


def test_a_launch_with_a_kiro_key_turns_on_api_key_sign_in(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "crew"
    environ = {**_environ(home, _key()), "KIRO_API_KEY": "kiro-key-value", ENV_RUN_AS: "owner:m-a"}
    code, recorder = _join(monkeypatch, environ, SignOut())
    assert code == 0
    raw = json.loads((home / "config.json").read_text(encoding="utf-8"))
    assert raw["agent"]["kas_api_key_sign_in"] is True
    [(_argv, env)] = recorder.calls
    assert env["KIRO_API_KEY"] == "kiro-key-value"
    assert "kiro-key-value" not in (home / "config.json").read_text(encoding="utf-8")


def test_a_launch_without_a_key_leaves_the_flag_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "crew"
    code, _ = _join(monkeypatch, {**_environ(home, _key()), ENV_RUN_AS: "owner:m-a"}, SignOut())
    assert code == 0
    raw = json.loads((home / "config.json").read_text(encoding="utf-8"))
    assert "kas_api_key_sign_in" not in raw["agent"]


def test_the_stored_sign_in_goes_on_a_service_account_and_on_a_change_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "crew"

    def start(run_as: str) -> int:
        sign_out = SignOut()
        code, _ = _join(monkeypatch, {**_environ(home, _key()), ENV_RUN_AS: run_as}, sign_out)
        assert code == 0
        assert (home / join_identity.RUN_AS_FILE).read_text(encoding="utf-8").strip() == run_as
        return sign_out.calls

    assert start("owner:m-a") == 0  # the first start on the owner keeps their sign-in
    assert start("owner:m-a") == 0  # and so does every start on the same owner
    assert start("service:bot") == 1  # a service account never inherits one
    assert start("service:bot") == 1  # on every start, not only the first
    assert start("owner:m-a") == 1  # moving back drops the account's
    assert start("owner:m-a") == 0


def test_an_older_server_changes_nothing_about_the_sign_in(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "crew"
    sign_out = SignOut()
    code, _ = _join(monkeypatch, _environ(home, _key()), sign_out)
    assert code == 0 and sign_out.calls == 0
    assert not (home / join_identity.RUN_AS_FILE).exists()


def test_a_failed_sign_out_stops_the_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    home = tmp_path / "crew"
    environ = {**_environ(home, _key()), ENV_RUN_AS: "service:bot"}
    code, recorder = _join(monkeypatch, environ, SignOut(error=OSError("vault locked")))
    assert code == 1 and recorder.calls == []
    assert not (home / join_identity.RUN_AS_FILE).exists()
    assert "could not prepare" in capsys.readouterr().err


def test_signing_out_an_empty_vault_reports_nothing_dropped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "crew"
    home.mkdir()
    monkeypatch.setenv(ENV_HOME, str(home))
    assert join_identity.sign_out_stored() is False
