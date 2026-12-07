"""Connects in progress: the PKCE verifier and where the code must come back to.

A connect starts when the dashboard asks (``POST /api/private-servers/connect``)
and ends when the code comes back (``POST /api/private-servers/connect/finish``),
from the dashboard's own page the server redirected to, or typed by the person.
Between the two, this gateway alone holds the verifier: the code is worth
nothing without it, which is what makes a pasted code safe. Kept in memory,
bounded, ten minutes each; a finish spends its flow whether it works or not, so
a code is tried once.
"""

from __future__ import annotations

import base64
import hashlib
import secrets
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Callable, Optional

FLOW_TTL_SECONDS = 600.0
MAX_FLOWS = 64


@dataclass(frozen=True)
class Flow:
    state: str = field(repr=False)
    url: str
    name: str
    redirect_uri: str
    verifier: str = field(repr=False)
    expires_at: float

    @property
    def challenge(self) -> str:
        digest = hashlib.sha256(self.verifier.encode("ascii")).digest()
        return base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")


class Flows:
    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._flows: OrderedDict[str, Flow] = OrderedDict()

    def __len__(self) -> int:
        return len(self._flows)

    def start(self, url: str, name: str, redirect_uri: str) -> Flow:
        self._drop_expired()
        flow = Flow(
            state=secrets.token_urlsafe(24),
            url=url,
            name=name,
            redirect_uri=redirect_uri,
            verifier=secrets.token_urlsafe(48),
            expires_at=self._clock() + FLOW_TTL_SECONDS,
        )
        self._flows[flow.state] = flow
        while len(self._flows) > MAX_FLOWS:
            self._flows.popitem(last=False)
        return flow

    def spend(self, state: str) -> Optional[Flow]:
        """The flow *state* names, removed; ``None`` when unknown or expired."""
        flow = self._flows.pop(state, None) if isinstance(state, str) else None
        if flow is None or flow.expires_at <= self._clock():
            return None
        return flow

    def _drop_expired(self) -> None:
        now = self._clock()
        for key in [k for k, f in self._flows.items() if f.expires_at <= now]:
            del self._flows[key]
