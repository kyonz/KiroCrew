"""Private Shared Crews core: the config reader, the records and the relay tokens.

The tokens are checked with the Crew's own verifier (``relay_client.access_token``),
so a token this server mints is one a hosted Crew accepts, by construction.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest

from kiro_crew.private_crews import ids
from kiro_crew.private_crews.config import ConfigError, parse_config, resolve_secret
from kiro_crew.private_crews.store import MAX_TOKENS_PER_MEMBER, Store, StoreError
from kiro_crew.private_crews.tokens import Signer, TokenRefused
from kiro_crew.relay_client import access_token as crew_access_token
from kiro_crew.relay_client.protocol import ENDPOINT_ID_RE, USER_ID_RE
from kiro_crew.relay_client.token_source import HostCredential, host_binding, token_claims

ISSUER = "https://crews.example.com"


class Clock:
    def __init__(self, now: float = 1_800_000_000.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


def minimal(**over: Any) -> dict[str, Any]:
    raw: dict[str, Any] = {
        "public_url": ISSUER,
        "auth": {
            "providers": [
                {
                    "id": "okta",
                    "issuer": "https://example.okta.com",
                    "client_id": "abc",
                    "client_secret": "env:OKTA_SECRET",
                }
            ]
        },
        "sandboxes": {
            "profiles": [
                {"id": "std", "backend": "kubernetes", "image": "ghcr.io/example/crew:1"},
            ]
        },
    }
    raw.update(over)
    return raw


# -- config ----------------------------------------------------------------------------


def test_minimal_config_takes_its_defaults(tmp_path: Path) -> None:
    cfg = parse_config(minimal(), tmp_path)
    assert cfg.crew_domain == "crews.example.com"
    assert cfg.lease_url == ISSUER + "/cps"
    assert cfg.host_url == "wss://crews.example.com/_relay/host"
    assert cfg.default_profile == "std"
    assert cfg.hosted_ui is True
    assert cfg.crew_url("a" * 26) == "https://" + "a" * 26 + ".crews.example.com"
    assert cfg.profile("std").settings["namespace"] == "kirocrew"


@pytest.mark.parametrize(
    "change, field",
    [
        ({"public_url": "http://crews.example.com"}, "public_url"),
        ({"public_url": "https://crews.example.com/path"}, "public_url"),
        ({"crew_domain": "not a domain"}, "crew_domain"),
        ({"surprise": 1}, "unknown keys"),
        ({"auth": {"providers": [], "local_login": False}}, "auth.providers"),
        ({"auth": {"providers": [], "dev_login": True}}, "auth.dev_login"),
        ({"tls": {"cert": "/x"}}, "tls.cert"),
        ({"branding": {"accent_color": "red"}}, "branding.accent_color"),
        ({"trusted_proxies": ["nope"]}, "trusted_proxies"),
    ],
)
def test_a_bad_setting_is_refused_by_name(tmp_path: Path, change: dict, field: str) -> None:
    with pytest.raises(ConfigError, match=field.split(".")[0]):
        parse_config(minimal(**change), tmp_path)


@pytest.mark.parametrize("reserved", ["local", "dev"])
def test_an_oidc_provider_cannot_take_a_reserved_id(tmp_path: Path, reserved: str) -> None:
    # The member id hashes (provider, issuer, subject): a provider named "local"
    # whose issuer is "local" would sign its users in as the local accounts.
    raw = minimal()
    raw["auth"]["providers"][0]["id"] = reserved
    with pytest.raises(ConfigError, match="reserved"):
        parse_config(raw, tmp_path)


def test_a_secret_is_never_inline(tmp_path: Path) -> None:
    raw = minimal()
    raw["auth"]["providers"][0]["client_secret"] = "s3cr3t-value"
    with pytest.raises(ConfigError, match="reference"):
        parse_config(raw, tmp_path)


def test_a_profile_cannot_set_the_launch_contract(tmp_path: Path) -> None:
    raw = minimal()
    raw["sandboxes"]["profiles"][0]["env"] = {"KIROCREW_PRIVATE_CREWS_KEY": "x"}
    with pytest.raises(ConfigError, match="set by the server"):
        parse_config(raw, tmp_path)


def test_a_profile_takes_only_its_own_backend_section(tmp_path: Path) -> None:
    raw = minimal()
    raw["sandboxes"]["profiles"][0]["e2b"] = {"template": "x", "api_key": "env:K"}
    with pytest.raises(ConfigError, match="does not apply"):
        parse_config(raw, tmp_path)


def test_only_a_process_runner_profile_may_leave_out_the_image(tmp_path: Path) -> None:
    raw = minimal()
    raw["sandboxes"]["profiles"] = [
        {"id": "here", "backend": "runner", "runner": {"isolation": "process"}}
    ]
    assert parse_config(raw, tmp_path).profile("here").image == ""
    raw["sandboxes"]["profiles"] = [{"id": "box", "backend": "runner"}]
    with pytest.raises(ConfigError, match="image is required"):
        parse_config(raw, tmp_path)


def test_dev_login_is_loopback_only(tmp_path: Path) -> None:
    cfg = parse_config(
        minimal(public_url="http://127.0.0.1:8443", auth={"dev_login": True}), tmp_path
    )
    assert cfg.auth.dev_login and cfg.is_loopback


def test_resolve_secret_reads_env_and_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PC_TEST_SECRET", " value ")
    assert resolve_secret("env:PC_TEST_SECRET") == "value"
    secret = tmp_path / "s"
    secret.write_text("from-file\n", encoding="utf-8")
    assert resolve_secret(f"file:{secret}") == "from-file"
    monkeypatch.delenv("PC_TEST_SECRET")
    with pytest.raises(ConfigError, match="PC_TEST_SECRET"):
        resolve_secret("env:PC_TEST_SECRET")


# -- ids --------------------------------------------------------------------------------


def test_member_ids_are_stable_opaque_and_relay_safe() -> None:
    a = ids.member_id_for("okta", "https://i", "00u1")
    assert a == ids.member_id_for("okta", "https://i", "00u1")
    assert a != ids.member_id_for("entra", "https://i", "00u1")
    # Length-prefixed parts: moving a character between parts is another person.
    assert ids.member_id_for("ab", "c", "d") != ids.member_id_for("a", "bc", "d")
    assert ids.MEMBER_ID_RE.fullmatch(a) and USER_ID_RE.match(ids.relay_user_id(a))
    assert "00u1" not in a


def test_endpoint_ids_fit_the_relay_grammar() -> None:
    for _ in range(50):
        assert ENDPOINT_ID_RE.match(ids.new_endpoint_id())


# -- store ------------------------------------------------------------------------------


@pytest.fixture()
def store(tmp_path: Path) -> Store:
    s = Store(tmp_path / "state.db", clock=Clock())
    yield s
    s.close()


def _member(store: Store, subject: str, *, groups: tuple[str, ...] = (), admin: bool = False):
    return store.upsert_member(
        provider="okta",
        issuer="https://example.okta.com",
        subject=subject,
        email=f"{subject}@example.com",
        name=subject.title(),
        groups=groups,
        make_admin=admin,
    )


def test_a_member_holds_at_most_the_token_limit(store: Store) -> None:
    ana = _member(store, "ana")
    for n in range(MAX_TOKENS_PER_MEMBER):
        store.create_api_token(ana.id, f"t{n}")
    with pytest.raises(StoreError) as refused:
        store.create_api_token(ana.id, "one more")
    assert refused.value.code == "token_limit"
    assert len(store.api_tokens(ana.id)) == MAX_TOKENS_PER_MEMBER
    store.create_api_token(_member(store, "bo").id, "another person's")


def test_a_personal_crew_is_never_shared(store: Store) -> None:
    owner = _member(store, "ana")
    crew = store.create_crew(
        name="Mine", kind="personal", owner_id=owner.id, profile_id="std", max_per_owner=5
    )
    with pytest.raises(StoreError) as refused:
        store.add_share(crew.id, "member", _member(store, "bo").id, owner.id)
    assert refused.value.code == "personal_crew"


def test_a_team_crew_opens_for_its_owner_members_and_groups(store: Store) -> None:
    owner = _member(store, "ana")
    bo = _member(store, "bo")
    cy = _member(store, "cy", groups=("platform",))
    dee = _member(store, "dee")
    crew = store.create_crew(
        name="Team", kind="team", owner_id=owner.id, profile_id="std", max_per_owner=5
    )
    store.add_share(crew.id, "member", bo.id, owner.id)
    store.add_share(crew.id, "group", cy.group_keys[0], owner.id)
    assert store.can_open(owner, crew)
    assert store.can_open(bo, crew)
    assert store.can_open(cy, crew)
    assert not store.can_open(dee, crew)
    assert [c.id for c in store.crews_visible_to(cy)] == [crew.id]
    assert store.crews_visible_to(dee) == []


def test_a_removed_share_or_disabled_member_ends_access(store: Store) -> None:
    owner = _member(store, "ana", admin=True)
    bo = _member(store, "bo")
    crew = store.create_crew(
        name="Team", kind="team", owner_id=owner.id, profile_id="std", max_per_owner=5
    )
    share = store.add_share(crew.id, "member", bo.id, owner.id)
    store.remove_share(crew.id, share.id)
    assert not store.can_open(bo, crew)
    store.add_share(crew.id, "member", bo.id, owner.id)
    disabled = store.set_member_status(bo.id, "disabled")
    assert disabled is not None and not store.can_open(disabled, crew)


def test_the_last_admin_cannot_be_demoted_or_disabled(store: Store) -> None:
    admin = _member(store, "ana", admin=True)
    for change in (
        lambda: store.set_member_role(admin.id, "member"),
        lambda: store.set_member_status(admin.id, "disabled"),
    ):
        with pytest.raises(StoreError) as refused:
            change()
        assert refused.value.code == "last_admin"


def test_the_crew_limit_holds(store: Store) -> None:
    owner = _member(store, "ana")
    store.create_crew(name="a", kind="team", owner_id=owner.id, profile_id="s", max_per_owner=1)
    with pytest.raises(StoreError) as refused:
        store.create_crew(name="b", kind="team", owner_id=owner.id, profile_id="s", max_per_owner=1)
    assert refused.value.code == "crew_limit"


def test_a_lease_is_held_by_one_instance_until_it_lapses(store: Store) -> None:
    owner = _member(store, "ana")
    crew = store.create_crew(
        name="a", kind="team", owner_id=owner.id, profile_id="s", max_per_owner=1
    )
    held, blocking = store.hold_lease(crew.id, "inst-1", 300)
    assert held is not None and blocking is None and held.lease_version == 1
    held2, blocking = store.hold_lease(crew.id, "inst-2", 300)
    assert held2 is None and blocking is not None and blocking.instance_id == "inst-1"
    assert isinstance(store.clock, Clock)
    store.clock.now += 301
    held3, _ = store.hold_lease(crew.id, "inst-2", 300)
    assert held3 is not None and held3.lease_version == 2


def test_secrets_are_stored_as_digests_only(store: Store, tmp_path: Path) -> None:
    owner = _member(store, "ana")
    crew = store.create_crew(
        name="a", kind="team", owner_id=owner.id, profile_id="s", max_per_owner=1
    )
    key = store.rotate_crew_key(crew.id)
    _, token = store.create_api_token(owner.id, "ci")
    ticket = store.create_ticket(owner.id, crew.id, "/chat", 60)
    store.close()
    raw = (tmp_path / "state.db").read_bytes()
    for secret in (key, token, ticket):
        assert secret.encode() not in raw


def test_a_crew_key_works_until_rotated(store: Store) -> None:
    owner = _member(store, "ana")
    crew = store.create_crew(
        name="a", kind="team", owner_id=owner.id, profile_id="s", max_per_owner=1
    )
    first = store.rotate_crew_key(crew.id)
    assert store.crew_for_key(first).id == crew.id
    second = store.rotate_crew_key(crew.id)
    assert store.crew_for_key(first) is None and store.crew_for_key(second).id == crew.id


def test_a_ticket_is_spent_once_and_only_for_its_crew(store: Store) -> None:
    owner = _member(store, "ana")
    a = store.create_crew(name="a", kind="team", owner_id=owner.id, profile_id="s", max_per_owner=2)
    b = store.create_crew(name="b", kind="team", owner_id=owner.id, profile_id="s", max_per_owner=2)
    ticket = store.create_ticket(owner.id, a.id, "/chat", 60)
    assert store.redeem_ticket(ticket, b.id) is None
    ticket = store.create_ticket(owner.id, a.id, "/chat", 60)
    assert store.redeem_ticket(ticket, a.id).path == "/chat"
    assert store.redeem_ticket(ticket, a.id) is None


def test_a_registration_token_registers_one_runner(store: Store) -> None:
    admin = _member(store, "ana", admin=True)
    token = store.create_registration_token(admin.id, ("gpu", "linux"), 600)
    runner, secret = store.register_runner(token, name="r1", labels=("linux",), capacity=4, info={})
    assert runner.labels == ("linux",)
    assert store.runner_for_token(secret).id == runner.id
    with pytest.raises(StoreError):
        store.register_runner(token, name="r2", labels=(), capacity=1, info={})


def test_runner_work_is_claimed_once_and_superseded_by_newer_work(store: Store) -> None:
    admin = _member(store, "ana", admin=True)
    runner, _ = store.register_runner(
        store.create_registration_token(admin.id, (), 600), name="r", labels=(), capacity=1, info={}
    )
    store.enqueue_work(runner.id, "c-1", "start", {})
    newer = store.enqueue_work(runner.id, "c-1", "stop", {})
    claimed = store.claim_work(runner.id)
    assert [w.id for w in claimed] == [newer]
    assert store.claim_work(runner.id) == []
    done = store.finish_work(runner.id, newer, True, {"ok": True})
    assert done is not None and done.state == "done"


# -- tokens -----------------------------------------------------------------------------


@pytest.fixture()
def signer(tmp_path: Path) -> Signer:
    return Signer.load_or_create(tmp_path, ISSUER, "private", clock=Clock())


def test_the_signing_key_persists(tmp_path: Path) -> None:
    a = Signer.load_or_create(tmp_path, ISSUER, "private")
    b = Signer.load_or_create(tmp_path, ISSUER, "private")
    assert a.kid == b.kid


def test_a_rotation_keeps_the_old_key_published(tmp_path: Path) -> None:
    old = Signer.load_or_create(tmp_path, ISSUER, "private", clock=Clock())
    token, _ = old.mint_host_token(
        endpoint_id=ids.new_endpoint_id(), kind="team", subject="c-x", instance_id="i"
    )
    Signer.rotate(tmp_path)
    new = Signer.load_or_create(tmp_path, ISSUER, "private", clock=Clock())
    assert new.kid != old.kid and len(new.key_set()["keys"]) == 2
    assert new.verify_host_token(token).instance_id == "i"


def test_a_host_token_names_what_the_crew_binds(signer: Signer) -> None:
    endpoint = ids.new_endpoint_id()
    member = ids.member_id_for("okta", "https://i", "x")
    token, claims = signer.mint_host_token(
        endpoint_id=endpoint, kind="personal", subject=member, instance_id="inst"
    )
    assert host_binding(HostCredential(token=token)) == ("personal", member)
    scope = crew_access_token.access_scope(token_claims(token))
    assert scope is not None and scope.issuer == ISSUER and scope.endpoint_id == endpoint
    assert signer.verify_host_token(token) == claims


def test_the_crews_own_verifier_accepts_an_access_token(signer: Signer) -> None:
    endpoint = ids.new_endpoint_id()
    host, _ = signer.mint_host_token(
        endpoint_id=endpoint, kind="team", subject="c-x", instance_id="i"
    )
    user = ids.member_id_for("okta", "https://i", "x")
    access, _ = signer.mint_access_token(user=user, endpoint_id=endpoint, kind="team")

    async def fetch(url: str) -> bytes:
        assert url == ISSUER + "/.well-known/jwks.json"
        return json.dumps(signer.key_set()).encode()

    verifier = crew_access_token.AccessTokenVerifier(fetch=fetch, clock=signer.clock)
    scope = crew_access_token.access_scope(token_claims(host))
    assert asyncio.run(verifier.verify(access, scope=scope, user=user)) == user


@pytest.mark.parametrize("mutate", ["sig", "type", "expired", "issuer"])
def test_a_tampered_or_stale_token_is_refused(tmp_path: Path, mutate: str) -> None:
    clock = Clock()
    signer = Signer.load_or_create(tmp_path, ISSUER, "private", clock=clock)
    endpoint = ids.new_endpoint_id()
    host, _ = signer.mint_host_token(
        endpoint_id=endpoint, kind="team", subject="c", instance_id="i"
    )
    if mutate == "sig":
        head, body, sig = host.split(".")
        host = f"{head}.{body}.{'A' * len(sig)}"
        with pytest.raises(TokenRefused):
            signer.verify_host_token(host)
    elif mutate == "type":
        access, _ = signer.mint_access_token(user="m-x", endpoint_id=endpoint, kind="team")
        with pytest.raises(TokenRefused, match="type"):
            signer.verify_host_token(access)
    elif mutate == "expired":
        clock.now += 300 + 31
        with pytest.raises(TokenRefused, match="expired"):
            signer.verify_host_token(host)
    else:
        other = Signer.load_or_create(tmp_path, "https://other.example.com", "private", clock=clock)
        with pytest.raises(TokenRefused, match="audience"):
            other.verify_host_token(host)
