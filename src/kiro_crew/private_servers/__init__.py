"""Private Shared Crews servers, from the client side: connect, list, open, disconnect.

A person connects this gateway to their organization's self-hosted Private
Shared Crews server (:mod:`kiro_crew.private_crews`) from Settings > Remote
Crew. :mod:`.client` makes the calls to the server, :mod:`.flows` holds a
connect in progress (the PKCE verifier), and :mod:`.store` keeps each server's
row in config and its member token in the secrets vault. The
``/api/private-servers`` routes (:mod:`kiro_crew.dashboard.handlers.private_servers`)
put them together.
"""
