# An E2B template for Private Shared Crews sandboxes.
#
#   e2b template build -c e2b.toml
#
# then name the template in a profile:
#   {"id": "e2b", "backend": "e2b",
#    "e2b": {"api_key": "env:E2B_API_KEY", "template": "kirocrew-crew"}}
#
# The template is the Kiro Crew image: `kirocrew` and `kiro-cli` are installed
# system-wide there, so the sandbox's own user (`user`, home /home/user) runs
# them. No start command is set: a template's start command runs when the
# template is built and cannot see a sandbox's environment, so the server starts
# `kirocrew private-crews join` itself, through the sandbox's process API, with
# the crew key in that process's environment alone
# (src/kiro_crew/private_crews/sandboxes/e2b.py).
FROM ghcr.io/kirodotdev/kirocrew:stable

# E2B builds the sandbox as root and creates its own user.
USER root
