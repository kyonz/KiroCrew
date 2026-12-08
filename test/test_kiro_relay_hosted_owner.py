"""The relayed owner of a Crew a Private Shared Crews server launched.

Every Crew such a server launches is a team Crew on the relay, so the relay makes
each person it delivers a teammate. The one exception is the person the launch
names as the Crew's owner (``KIROCREW_PRIVATE_CREWS_OWNER``), and only on a host
connection that very server issued (``hosted_sign_in.hosted_relay_owner``): the
ingress binds them as OWNER, so they keep the Terminal and every owner surface on
a shared Crew. A team Crew on Kiro's relay never names one, so every caller there
stays a teammate, the launch's owner included.
"""

from __future__ import annotations

import pytest

from kiro_crew import hosted_sign_in
from kiro_crew.dashboard.kiro_relay.caller import CrewKind, HostBinding, RelayCallerKind
from kiro_crew.dashboard.kiro_relay.ingress import RelayIngress
from kiro_crew.relay_client.ingress import LoopbackIngress

OWNER = "m-" + "a" * 26
TEAMMATE = "m-" + "b" * 26
SERVER = "https://crews.example.com"
KIRO_RELAY = "https://relay.kiro.dev"


def _launch(monkeypatch: pytest.MonkeyPatch, owner: str = OWNER) -> None:
    monkeypatch.setenv(hosted_sign_in.ENV_SERVER_URL, SERVER)
    monkeypatch.setenv(hosted_sign_in.ENV_RUN_AS, f"owner:{OWNER}")
    monkeypatch.setenv(hosted_sign_in.ENV_OWNER, owner)


def _bound(issuer: str, crew_kind: str = "team", owner_user_id: str = "") -> HostBinding:
    gateway = RelayIngress(enabled=True)
    ingress = LoopbackIngress("127.0.0.1", 1, gateway=gateway, max_ws_message_bytes=1024)
    ingress.bind_host(crew_kind=crew_kind, owner_user_id=owner_user_id, issuer=issuer)
    binding = gateway.binding
    assert binding is not None
    return binding


def _kind(binding: HostBinding, user: str) -> RelayCallerKind | None:
    caller = binding.caller_for(user)
    return caller.kind if caller is not None else None


def test_the_launching_servers_connection_binds_the_launchs_owner(monkeypatch) -> None:
    _launch(monkeypatch)
    binding = _bound(SERVER)
    assert binding.hosted_owner_user_id == OWNER
    assert _kind(binding, OWNER) is RelayCallerKind.OWNER
    assert _kind(binding, TEAMMATE) is RelayCallerKind.TEAMMATE


@pytest.mark.parametrize("issuer", (KIRO_RELAY, "", "https://crews.example.com.evil.test"))
def test_any_other_connection_keeps_every_caller_a_teammate(monkeypatch, issuer: str) -> None:
    _launch(monkeypatch)
    binding = _bound(issuer)
    assert binding.hosted_owner_user_id == ""
    assert _kind(binding, OWNER) is RelayCallerKind.TEAMMATE
    assert _kind(binding, TEAMMATE) is RelayCallerKind.TEAMMATE


def test_a_kiro_relay_team_crew_is_unchanged_without_a_launch(monkeypatch) -> None:
    for name in (hosted_sign_in.ENV_SERVER_URL, hosted_sign_in.ENV_OWNER):
        monkeypatch.delenv(name, raising=False)
    binding = _bound(KIRO_RELAY)
    assert binding == HostBinding(crew_kind=CrewKind.TEAM)
    assert _kind(binding, OWNER) is RelayCallerKind.TEAMMATE


def test_a_personal_crew_never_takes_a_hosted_owner(monkeypatch) -> None:
    _launch(monkeypatch)
    binding = _bound(SERVER, crew_kind="personal", owner_user_id=TEAMMATE)
    assert binding.hosted_owner_user_id == ""
    assert _kind(binding, TEAMMATE) is RelayCallerKind.OWNER
    assert _kind(binding, OWNER) is None


def test_only_a_team_binding_names_a_hosted_owner_by_a_relay_id() -> None:
    with pytest.raises(ValueError):
        HostBinding(crew_kind=CrewKind.PERSONAL, owner_user_id=OWNER, hosted_owner_user_id=OWNER)
    with pytest.raises(ValueError):
        HostBinding(crew_kind=CrewKind.TEAM, hosted_owner_user_id="not a relay id")
    binding = HostBinding(crew_kind=CrewKind.TEAM, hosted_owner_user_id=OWNER)
    # The comparison is exact: no case folding.
    assert _kind(binding, OWNER.upper().replace("M-", "m-")) is RelayCallerKind.TEAMMATE
