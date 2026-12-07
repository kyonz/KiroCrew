"""``kirocrew embed``: the owner's command line for Embedding (Crew Anywhere).

* ``hosts list`` / ``hosts add --name N --origin O [--origin O ...]`` /
  ``hosts remove <id>`` -- the host keys a console's backend mints embed tokens
  with. Works on the store directly (``embedding.hosts``), gateway running or
  not. ``add`` prints the key once; it is never shown again.
* ``token --origin O [--component C ...] [--ttl SECONDS] [--session ID]`` -- mint
  an embed token through the running gateway, exactly as the dashboard does
  (``POST /api/embed/tokens``), and print its ``embed_url``.

Operator administration, NOT an agent tool, and deliberately not an MCP tool:
every verb hands out or revokes a credential that acts as the owner. An agent
cannot use it from its sandbox either: the host store's directory is masked
there, and ``token`` needs ``/api/token/local``, which refuses a sandboxed
process.
"""

from __future__ import annotations

import argparse
import json
import sys
import urllib.error
import urllib.request
from typing import Any

_REQUEST_TIMEOUT = 20.0
#: Lifetime of the owner session ``token`` borrows to call the mint route.
_SESSION_TTL = "5m"


def register_parser(sub: Any) -> None:
    from kiro_crew import cli_help

    parser = cli_help.add_command(sub, "embed")
    verbs = parser.add_subparsers(dest="embed_command", metavar="<command>")
    verbs.required = True

    hosts = verbs.add_parser("hosts", help="Manage the host keys consoles mint embed tokens with")
    host_verbs = hosts.add_subparsers(dest="embed_hosts_command", metavar="<command>")
    host_verbs.required = True
    listing = host_verbs.add_parser("list", help="List registered hosts (never their keys)")
    listing.add_argument("--json", action="store_true", help="Print JSON")
    add = host_verbs.add_parser("add", help="Register a host and print its key once")
    add.add_argument("--name", required=True, help="A label for the console, 1 to 64 characters")
    add.add_argument(
        "--origin",
        action="append",
        required=True,
        help="An origin the host may mint for, such as https://console.example.com (repeat)",
    )
    add.add_argument("--json", action="store_true", help="Print JSON")
    remove = host_verbs.add_parser("remove", help="Remove a host; its key and sessions end")
    remove.add_argument("host_id", help="The host's id, from 'kirocrew embed hosts list'")

    token = verbs.add_parser("token", help="Mint an embed token and print its embed URL")
    token.add_argument("--origin", required=True, help="The console origin that will frame it")
    token.add_argument(
        "--component",
        action="append",
        default=None,
        help="A component it may open: chat, sessions, settings, projects, channels "
        "(repeat; the first is where it lands; default: every enabled one)",
    )
    token.add_argument("--ttl", type=int, default=None, help="Lifetime in seconds")
    token.add_argument("--session", default=None, help="A chat session to open")
    token.add_argument("--port", type=int, default=None, help="Dashboard port")
    token.add_argument("--json", action="store_true", help="Print the whole JSON answer")


def _err(message: str) -> int:
    print(f"❌ {message}", file=sys.stderr)
    return 1


def _hosts(args: argparse.Namespace) -> int:
    from kiro_crew.embedding import hosts as store

    try:
        if args.embed_hosts_command == "list":
            records = store.list_hosts()
            if args.json:
                print(json.dumps({"hosts": [r.public() for r in records]}, indent=2))
            elif not records:
                print("No hosts registered. Add one with: kirocrew embed hosts add")
            for rec in records if not args.json else []:
                print(f"{rec.id}  {rec.name}  {', '.join(rec.origins)}  {rec.key_prefix}…")
            return 0
        if args.embed_hosts_command == "add":
            record, key = store.add_host(args.name, list(args.origin))
            if args.json:
                print(json.dumps({"host": record.public(), "key": key}, indent=2))
            else:
                print(f"Added host {record.id} ({record.name}).")
                print("Its key is shown once; store it in the console backend's secrets:")
                print(key)
            return 0
        if store.remove_host(args.host_id):
            print(f"Removed host {args.host_id}; its key and embedded sessions have ended.")
            return 0
        return _err(f"No host with id {args.host_id}.")
    except store.HostStoreError as exc:
        return _err(str(exc))


def _mint_body(args: argparse.Namespace) -> dict[str, Any]:
    body: dict[str, Any] = {"origin": args.origin}
    if args.component:
        body["components"] = list(args.component)
    if args.ttl is not None:
        body["ttl_seconds"] = args.ttl
    if args.session:
        body["session"] = args.session
    return body


def _token(args: argparse.Namespace) -> int:
    # Through the facade, the patch seam tests use for the peer-verified transport.
    from kiro_crew import cli_server as _server
    from kiro_crew.config.loader import read_local_secret
    from kiro_crew.port_resolution import resolve_client_port

    port = resolve_client_port(args.port)
    secret = read_local_secret(port, dial_host=_server._CLI_LOOPBACK)
    if not secret:
        return _err("Gateway not running — start it with: kirocrew gateway")
    base = f"http://{_server._CLI_LOOPBACK}:{port}"
    try:
        # An owner session for this one call, minted the way `kirocrew token
        # --bearer` mints one, over the peer-verified transport.
        session_req = urllib.request.Request(
            f"{base}/api/token/local?ttl={_SESSION_TTL}&kind=session",
            headers={"X-Local-Secret": secret},
        )
        with _server._owner_verified_secret_urlopen(
            session_req, port, timeout=_REQUEST_TIMEOUT, operation="embed_token"
        ) as resp:
            session = json.loads(resp.read()).get("token", "")
        if not session:
            return _err("The gateway returned no session.")
        mint_req = urllib.request.Request(
            f"{base}/api/embed/tokens",
            data=json.dumps(_mint_body(args)).encode("utf-8"),
            headers={"Content-Type": "application/json", "Cookie": f"mc_token_{port}={session}"},
            method="POST",
        )
        with _server._owner_verified_secret_urlopen(
            mint_req, port, timeout=_REQUEST_TIMEOUT, operation="embed_token"
        ) as resp:
            answer = json.loads(resp.read())
    except _server._GatewayPeerRefused as exc:
        return _err(f"Gateway ownership could not be verified on port {port}: {exc}")
    except urllib.error.HTTPError as exc:
        try:
            detail = json.loads(exc.read())
        except ValueError:
            detail = {}
        reason = detail.get("message") or detail.get("error") or exc.reason
        field = f" ({detail['field']})" if detail.get("field") else ""
        return _err(f"The gateway refused the mint: {reason}{field}")
    except OSError as exc:
        return _err(f"Could not reach the gateway on port {port}: {exc}")
    if args.json:
        print(json.dumps(answer, indent=2))
    else:
        print(answer.get("embed_url", ""))
    return 0


def run(args: argparse.Namespace) -> int:
    """Dispatch ``kirocrew embed``; the exit status."""
    if args.embed_command == "hosts":
        return _hosts(args)
    return _token(args)
