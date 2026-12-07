"""A lease from a loopback ``http`` dev server marks its host token ``loopback_http``.

That flag is what lets the Crew register the ``http`` origin a browser sends on a
Private Shared Crews ``--dev`` server (``protocol.crew_origin``); any other lease
service, a loopback ``https`` one included, leaves it off.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from test_relay_client_lease import FakeLeaseService, StepClock, answer, make_source

from kiro_crew.relay_client.lease import lease_url_is_loopback_http

pytestmark = pytest.mark.asyncio


async def test_a_loopback_http_lease_service_marks_the_credential(tmp_path: Path) -> None:
    async with FakeLeaseService() as lease:
        assert lease.url.startswith("http://127.0.0.1:")
        lease.queue(200, answer(0))
        source = make_source(lease, tmp_path, StepClock())
        try:
            credential = await source.current()
        finally:
            await source.aclose()
    assert credential.loopback_http is True
    # The advertised Crew URL itself stays https; only the origin is derived.
    assert credential.crew_url == answer(0)["crewUrl"]


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("http://127.0.0.1:8471/cps", True),
        ("http://localhost:8471/cps", True),
        ("http://[::1]:8471/cps", True),
        ("https://127.0.0.1:8471/cps", False),
        ("https://crews.example.com/cps", False),
        ("http://crews.example.com/cps", False),
        ("http://crews.localhost:8471/cps", False),
        ("", False),
    ],
)
async def test_only_a_plain_http_loopback_lease_url_is_a_dev_server(
    url: str, expected: bool
) -> None:
    assert lease_url_is_loopback_http(url) is expected
