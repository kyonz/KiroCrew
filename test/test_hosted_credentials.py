"""A hosted Crew's credential labels and their report to its server.

The Crew reports one label per kind of credential its owner signed it in with,
never a path or a value, so the server can warn the owner before they share the
Crew (``private_crews.share_credentials``). It reports when the gateway starts,
whenever the labels change, and hourly, and only on a Crew a Private Shared
Crews server launched.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from kiro_crew import hosted_credentials as hc
from kiro_crew import hosted_sign_in


@pytest.mark.parametrize(
    "label, ok",
    (
        ("kiro_sign_in", True),
        ("ssh_keys", True),
        ("harness_login:claude", True),
        ("harness_login:", False),
        ("harness_login:Claude Code", False),
        ("/home/ada/.ssh/id_rsa", False),
        ("password", False),
        (3, False),
    ),
)
def test_only_known_labels_are_reported(label: object, ok: bool) -> None:
    assert hc.is_label(label) is ok


def _quiet(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(hc, "_kiro_signed_in", lambda home: False)
    monkeypatch.setattr(hc, "_vault_labels", lambda: [])
    monkeypatch.setattr(hc, "_mcp_secrets", lambda: False)


def test_an_empty_home_holds_nothing(monkeypatch, tmp_path: Path) -> None:
    _quiet(monkeypatch)
    assert hc.inventory(tmp_path) == ()


def test_the_inventory_names_each_kind_found_and_never_a_path(monkeypatch, tmp_path) -> None:
    _quiet(monkeypatch)
    monkeypatch.setattr(hc, "_vault_labels", lambda: [hc.LABEL_LIMITED_TOKEN])
    (tmp_path / ".ssh").mkdir()
    (tmp_path / ".ssh" / "id_ed25519").write_text("not a real key", encoding="utf-8")
    (tmp_path / ".ssh" / "known_hosts").write_text("x", encoding="utf-8")
    (tmp_path / ".git-credentials").write_text("https://u:p@example.test", encoding="utf-8")
    (tmp_path / ".claude").mkdir()
    (tmp_path / ".claude" / ".credentials.json").write_text("{}", encoding="utf-8")
    labels = hc.inventory(tmp_path)
    assert labels == (
        hc.LABEL_GIT_CREDENTIALS,
        "harness_login:claude",
        hc.LABEL_LIMITED_TOKEN,
        hc.LABEL_SSH_KEYS,
    )
    assert not any(str(tmp_path) in label for label in labels)


def test_a_public_key_alone_is_not_a_credential(monkeypatch, tmp_path) -> None:
    _quiet(monkeypatch)
    (tmp_path / ".ssh").mkdir()
    (tmp_path / ".ssh" / "id_ed25519.pub").write_text("ssh-ed25519 AAAA", encoding="utf-8")
    assert hc.inventory(tmp_path) == ()


class _Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


class _Server:
    def __init__(self) -> None:
        self.reports: list[tuple[str, str, tuple[str, ...]]] = []
        self.ok = True

    async def __call__(self, url: str, key: str, labels: tuple[str, ...]) -> bool:
        self.reports.append((url, key, labels))
        return self.ok


def _reporter(labels: list[tuple[str, ...]], server: _Server, clock: _Clock, key: str = "ck"):
    return hc.CredentialReporter(
        "https://crews.example.com/",
        read=lambda: labels[0],
        key=lambda: key,
        send=server,
        monotonic=clock,
    )


@pytest.mark.asyncio
async def test_the_report_goes_out_on_start_on_change_and_hourly() -> None:
    labels = [("ssh_keys",)]
    server, clock = _Server(), _Clock()
    reporter = _reporter(labels, server, clock)
    assert await reporter.check_once()
    assert server.reports == [("https://crews.example.com", "ck", ("ssh_keys",))]
    clock.now += hc.CHECK_SECONDS
    assert not await reporter.check_once()
    labels[0] = ("kiro_sign_in", "ssh_keys")
    assert await reporter.check_once()
    clock.now += hc.RESEND_SECONDS
    assert await reporter.check_once()
    assert [r[2] for r in server.reports] == [
        ("ssh_keys",),
        ("kiro_sign_in", "ssh_keys"),
        ("kiro_sign_in", "ssh_keys"),
    ]


@pytest.mark.asyncio
async def test_a_refused_report_is_retried_and_no_key_sends_nothing() -> None:
    labels = [("ssh_keys",)]
    server, clock = _Server(), _Clock()
    server.ok = False
    reporter = _reporter(labels, server, clock)
    assert not await reporter.check_once()
    server.ok = True
    assert await reporter.check_once()
    assert len(server.reports) == 2
    keyless = _reporter(labels, _Server(), clock, key="")
    assert not await keyless.check_once()


@pytest.mark.asyncio
async def test_only_a_hosted_crew_reports(monkeypatch) -> None:
    assert hc.start({}) is None
    ran = asyncio.Event()

    async def _run(self) -> None:
        ran.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(hc.CredentialReporter, "run", _run)
    task = hc.start({hosted_sign_in.ENV_SERVER_URL: "https://crews.example.com"})
    assert task is not None
    # A second start while one runs starts nothing more.
    assert hc.start({hosted_sign_in.ENV_SERVER_URL: "https://crews.example.com"}) is None
    await asyncio.wait_for(ran.wait(), timeout=5)
    await asyncio.wait_for(hc.stop(), timeout=5)
    assert task.cancelled()
    await hc.stop()
