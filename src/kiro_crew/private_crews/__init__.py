"""Private Shared Crews: the server an organization runs to host its own Crews.

People sign in with the organization's OpenID Connect provider, get Crews that run
in sandboxes the organization controls, and share team Crews with each other. The
server speaks the Kiro relay protocol v1 server side, so a hosted Crew reaches it
with the relay client Crew already ships and attributes every person through the
Shared Crew primitives unchanged. Contract: ``docs/system-specs/modules/private-crews.md``.

Modules:

* :mod:`~kiro_crew.private_crews.ids` -- identifiers and their grammars.
* :mod:`~kiro_crew.private_crews.config` -- the server's own config file.
* :mod:`~kiro_crew.private_crews.store` -- members, Crews, shares, keys, runners, audit.
* :mod:`~kiro_crew.private_crews.tokens` -- the ES256 key, host and access tokens.
* :mod:`~kiro_crew.private_crews.oidc` and :mod:`~kiro_crew.private_crews.web_auth` --
  sign-in, sessions, API tokens.
* :mod:`~kiro_crew.private_crews.lease_service` -- the awsJson lease and viewer calls.
* :mod:`~kiro_crew.private_crews.relay` -- the host leg and the viewer leg.
* :mod:`~kiro_crew.private_crews.sandboxes` -- runner, Kubernetes and E2B backends.
* :mod:`~kiro_crew.private_crews.api` -- the ``/api/v1`` JSON API.
* :mod:`~kiro_crew.private_crews.server` -- the web app and its lifecycle.

Nothing in the Crew gateway imports this package.
"""
