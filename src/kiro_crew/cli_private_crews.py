"""``kirocrew private-crews``: set up, run and administer a Private Shared Crews server.

* ``init`` writes ``server.json`` under the server's home and creates its signing
  key. It never overwrites a config without ``--force``, and it validates what it
  writes with the reader the server uses, so a config ``init`` writes is one
  ``serve`` accepts. ``--public-url`` (or only ``--port``, for a loopback trial)
  is enough: sign-in providers and everything else are set up in the portal
  after first boot, and the identity provider flags remain for a scripted setup.
* ``serve`` runs the server in the foreground, printing the setup code while the
  server has no administrator.
* ``migrate`` brings the server's records to this version's schema and, for a
  cluster, creates the signing key the replicas share; run it once, as a Job,
  before rolling replicas onto a new version.
* ``admin setup-code``, ``admin registration-token``, ``admin promote`` and
  ``admin rotate-keys`` work on the server's own records (``state.db``, or the
  cluster's shared database), for the first admin and for recovery when nobody
  can sign in.
* ``runner`` and ``join`` hand the rest of the line to the sandboxes part
  (``private_crews.sandboxes.runner_agent`` and ``.join``).

An operator command, not an LLM-facing one: it manages a server, so it has no MCP
twin. Contract: ``docs/system-specs/modules/private-crews.md`` section 7.
"""

from __future__ import annotations

import argparse
import importlib
import json
import logging
import os
import re
import sys
from typing import Any, Sequence

RUNNER_MODULE = "kiro_crew.private_crews.sandboxes.runner_agent"
JOIN_MODULE = "kiro_crew.private_crews.sandboxes.join"
DEV_PROVIDER_NOTE = "Developer sign-in is on: anyone on this computer can sign in as anyone."
_LABEL_RE = re.compile(r"[a-z0-9][a-z0-9_.-]{0,62}")
_MAX_REGISTRATION_HOURS = 168


def _err(message: str) -> None:
    print(f"kirocrew private-crews: {message}", file=sys.stderr)


def _dev_profile() -> dict[str, Any]:
    return {
        "id": "local",
        "name": "This computer",
        "backend": "runner",
        "image": "process",
        "runner": {"isolation": "process", "labels": []},
    }


def init_config(args: argparse.Namespace) -> dict[str, Any]:
    """The ``server.json`` content ``init`` writes for ``args`` (not yet validated)."""
    from urllib.parse import urlsplit

    from kiro_crew.private_crews.config import DEFAULT_PORT
    from kiro_crew.relay_client.protocol import is_loopback_host

    port = args.port or DEFAULT_PORT
    public_url = args.public_url or f"http://localhost:{port}"
    try:
        loopback = is_loopback_host(urlsplit(public_url).hostname or "")
    except ValueError:
        loopback = False
    raw: dict[str, Any] = {
        "version": 1,
        "public_url": public_url,
        "listen": {"host": "127.0.0.1" if args.dev or loopback else "0.0.0.0", "port": port},
    }
    if args.crew_domain:
        raw["crew_domain"] = args.crew_domain
    auth: dict[str, Any] = {"admins": [a.strip().lower() for a in args.admin if a.strip()]}
    providers: list[dict[str, Any]] = []
    if args.issuer or args.client_id:
        provider: dict[str, Any] = {
            "id": "oidc",
            "name": "Single sign-on",
            "issuer": args.issuer,
            "client_id": args.client_id,
        }
        if args.client_secret:
            provider["client_secret"] = args.client_secret
        providers.append(provider)
    if args.saml_metadata_url:
        providers.append(
            {
                "type": "saml",
                "id": args.saml_provider_id,
                "name": "SAML single sign-on" if providers else "Single sign-on",
                "metadata_url": args.saml_metadata_url,
            }
        )
    for provider in providers:
        if args.allowed_domain:
            provider["allowed_domains"] = [d.strip().lower() for d in args.allowed_domain]
    if providers:
        auth["providers"] = providers
    if args.dev:
        auth["dev_login"] = True
        raw["sandboxes"] = {"profiles": [_dev_profile()], "default_profile": "local"}
    raw["auth"] = auth
    return raw


def cmd_init(args: argparse.Namespace) -> int:
    from kiro_crew.owner_only_files import mkdirs_owner_only, write_text_owner_only
    from kiro_crew.private_crews.config import (
        CONFIG_FILE,
        ConfigError,
        parse_config,
        server_home,
    )
    from kiro_crew.private_crews.tokens import Signer

    home = server_home(args.home)
    path = home / CONFIG_FILE
    if path.exists() and not args.force:
        _err(f"{path} already exists; pass --force to replace it")
        return 1
    if bool(args.issuer) != bool(args.client_id):
        _err("give --issuer and --client-id together")
        return 2
    raw = init_config(args)
    try:
        config = parse_config(raw, home)
    except ConfigError as exc:
        _err(str(exc))
        return 2
    mkdirs_owner_only(home)
    write_text_owner_only(path, json.dumps(raw, indent=2) + "\n")
    Signer.load_or_create(home, config.public_url, config.region)
    print(f"Wrote {path}")
    print(f"Signing key: {home / 'keys'}")
    if config.auth.dev_login:
        print(DEV_PROVIDER_NOTE)
    from kiro_crew.private_crews.setup import has_admin_path

    if not config.profiles:
        print("Add a sandbox profile in the portal's settings before anyone creates a Crew.")
    print(f"Start it with: kirocrew private-crews serve --home {home}")
    print(f"Then open {config.public_url}")
    if not has_admin_path(config):
        print(
            "On first start the server prints a setup code; enter it on that page to create"
            " the first administrator, then add sign-in providers in Settings."
        )
    return 0


def _load(home_arg: str | None) -> Any:
    from kiro_crew.private_crews.config import ConfigError, load_config, server_home

    try:
        return load_config(server_home(home_arg))
    except ConfigError as exc:
        _err(str(exc))
        return None


def _open_store(config: Any) -> Any:
    """The records ``config`` names, or ``None`` after saying why they cannot be opened."""
    from kiro_crew.private_crews.config import ConfigError
    from kiro_crew.private_crews.store import Store, StoreError

    try:
        return Store.for_config(config)
    except (ConfigError, StoreError) as exc:
        _err(str(exc))
        return None


def cmd_migrate(args: argparse.Namespace) -> int:
    config = _load(args.home)
    if config is None:
        return 2
    store = _open_store(config)
    if store is None:
        return 2
    try:
        if config.cluster.enabled:
            from kiro_crew.private_crews.secret_box import KEY_ENV, SecretBox
            from kiro_crew.private_crews.tokens import Signer

            if not os.environ.get(KEY_ENV, "").strip():
                _err(f"a cluster needs {KEY_ENV}: every replica must share one secret key")
                return 2
            box = SecretBox.for_home(config.home)
            Signer.load_or_create_shared(store, box, config.public_url, config.region)
    finally:
        store.close()
    print("The server's records are up to date.")
    return 0


def cmd_serve(args: argparse.Namespace) -> int:
    config = _load(args.home)
    if config is None:
        return 2
    from kiro_crew.private_crews.server import serve

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    serve(config)
    return 0


def cmd_registration_token(args: argparse.Namespace) -> int:
    config = _load(args.home)
    if config is None:
        return 2
    labels = tuple(sorted({label.strip().lower() for label in args.label}))
    if not all(_LABEL_RE.fullmatch(label) for label in labels):
        _err("a label is lower-case letters, digits, '.', '_' or '-'")
        return 2
    if not 1 <= args.hours <= _MAX_REGISTRATION_HOURS:
        _err(f"--hours must be from 1 to {_MAX_REGISTRATION_HOURS}")
        return 2
    from kiro_crew.private_crews.api_admin import runner_command

    store = _open_store(config)
    if store is None:
        return 2
    try:
        token = store.create_registration_token("cli", labels, args.hours * 3600)
        store.audit("cli", "runner.registration_token", "", labels=list(labels))
    finally:
        store.close()
    print("Run this on the machine that will run Crews (the token works once):")
    print()
    print(f"  {runner_command(config.public_url, token, labels=labels)}")
    return 0


def cmd_setup_code(args: argparse.Namespace) -> int:
    config = _load(args.home)
    if config is None:
        return 2
    from kiro_crew.private_crews.config import ConfigError
    from kiro_crew.private_crews.secret_box import SecretBox
    from kiro_crew.private_crews.settings import Settings
    from kiro_crew.private_crews.setup import ensure_code, setup_needed

    store = _open_store(config)
    if store is None:
        return 2
    try:
        box = SecretBox.for_home(config.home)
        try:
            effective = Settings(config, store, box).effective()
        except ConfigError as exc:
            _err(str(exc))
            return 2
        if not setup_needed(store, effective):
            _err("this server has an administrator (or a configured way to make one); no setup")
            return 1
        code = ensure_code(store, box)
    finally:
        store.close()
    print(f"Setup code: {code}")
    print(f"Open {config.public_url}/ and enter it to create the first administrator.")
    return 0


def cmd_promote(args: argparse.Namespace) -> int:
    config = _load(args.home)
    if config is None:
        return 2
    from kiro_crew.private_crews.store import ROLE_ADMIN

    store = _open_store(config)
    if store is None:
        return 2
    try:
        matches = store.members_by_email(args.email)
        if not matches:
            _err(
                f"no member signs in with the verified email {args.email};"
                " they must sign in once first"
            )
            return 1
        if len(matches) > 1:
            _err(
                f"{len(matches)} members sign in as {args.email} through different providers; "
                "promote one in the portal instead"
            )
            return 1
        store.set_member_role(matches[0].id, ROLE_ADMIN)
        store.audit("cli", "member.role", matches[0].id, role=ROLE_ADMIN)
    finally:
        store.close()
    print(f"{args.email} is now an admin.")
    return 0


def cmd_rotate_keys(args: argparse.Namespace) -> int:
    config = _load(args.home)
    if config is None:
        return 2
    from kiro_crew.private_crews.tokens import Signer

    if config.cluster.enabled:
        from kiro_crew.private_crews.cluster import SETTINGS_SIGNAL
        from kiro_crew.private_crews.secret_box import SecretBox

        store = _open_store(config)
        if store is None:
            return 2
        try:
            Signer.rotate_shared(store, SecretBox.for_home(config.home))
            # Every replica reloads its signer when the settings signal moves.
            store.bump_signal(SETTINGS_SIGNAL)
        finally:
            store.close()
        print("Made a new signing key; the previous one stays published until the next rotation.")
        print("Every replica starts signing with it within a few seconds.")
        return 0
    Signer.rotate(config.home)
    print("Made a new signing key; the previous one stays published until the next rotation.")
    print("Restart the server to start signing with it.")
    return 0


def delegate(module: str, argv: Sequence[str]) -> int:
    """Run ``module.main(argv)``; exit 2 with a clear line when the module is missing."""
    try:
        target = importlib.import_module(module)
    except ModuleNotFoundError as exc:
        if exc.name and (module == exc.name or module.startswith(exc.name + ".")):
            _err(f"this install has no {module}; update Kiro Crew")
            return 2
        raise
    main = getattr(target, "main", None)
    if not callable(main):
        _err(f"{module} has no main()")
        return 2
    return int(main(list(argv)) or 0)


def run(args: argparse.Namespace) -> int:
    command = args.pc_command
    if command == "init":
        return cmd_init(args)
    if command == "serve":
        return cmd_serve(args)
    if command == "migrate":
        return cmd_migrate(args)
    if command == "runner":
        return delegate(RUNNER_MODULE, args.pc_args)
    if command == "join":
        return delegate(JOIN_MODULE, args.pc_args)
    if command == "admin":
        return {
            "setup-code": cmd_setup_code,
            "registration-token": cmd_registration_token,
            "promote": cmd_promote,
            "rotate-keys": cmd_rotate_keys,
        }[args.pc_admin_command](args)
    _err(f"unknown command {command!r}")
    return 2
