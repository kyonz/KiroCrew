"""Seed a load-test server home: config, members, Crews, shares, keys and runners.

Writes ``server.json`` and ``state.db`` under the home, and ``manifest.json`` with
what the simulators need (crew keys, runner tokens, usernames, API tokens). Every
secret here is a throwaway made for one run on loopback.
"""

from __future__ import annotations

import json
import random
from pathlib import Path
from typing import Any

from common import CREW_DOMAIN, FAKE_E2B_KEY, FAKE_E2B_KEY_ENV, PASSWORD, PUBLIC_URL

from kiro_crew.private_crews.passwords import hash_password
from kiro_crew.private_crews.sandboxes.base import sandbox_name
from kiro_crew.private_crews.sandboxes.e2b import key_fingerprint
from kiro_crew.private_crews.store import Store

BACKENDS = ("kubernetes", "e2b", "runner")
RUNNER_CAPACITY = 256
#: People each team Crew is shared with.
TEAM_SHARE_SIZE = 10
#: Everyone starts the run signed in earlier in the day, as a 12-hour session.
SESSION_SECONDS = 12 * 3600


def server_config(cloud_url: str) -> dict[str, Any]:
    return {
        "public_url": PUBLIC_URL,
        "crew_domain": CREW_DOMAIN,
        "listen": {"host": "127.0.0.1", "port": 8443},
        "auth": {"local_login": True},
        "limits": {"crews_per_member": 50},
        "sandboxes": {
            "default_profile": "kubernetes",
            "profiles": [
                {
                    "id": "kubernetes",
                    "backend": "kubernetes",
                    "image": "ghcr.io/example/crew:1",
                    "kubernetes": {"api_url": cloud_url, "namespace": "kirocrew"},
                },
                {
                    "id": "e2b",
                    "backend": "e2b",
                    "e2b": {
                        "api_url": cloud_url,
                        "api_key": f"env:{FAKE_E2B_KEY_ENV}",
                        "template": "kirocrew",
                    },
                },
                {
                    "id": "runner",
                    "backend": "runner",
                    "image": "ghcr.io/example/crew:1",
                    "runner": {"labels": []},
                },
            ],
        },
    }


def seed(home: Path, *, members: int, crews: int, cloud_url: str, seed_value: int = 7) -> dict:
    rng = random.Random(seed_value)
    home.mkdir(parents=True, exist_ok=True)
    (home / "server.json").write_text(json.dumps(server_config(cloud_url)), encoding="utf-8")
    store = Store.open(home)
    password_hash = hash_password(PASSWORD)
    admin = store.create_first_admin(
        username="admin", email="admin@example.com", name="Admin", password_hash=password_hash
    )
    people: list[dict[str, str]] = []
    with store._tx() as db:
        for i in range(members):
            username = f"user{i:05d}"
            member_id = store._insert_local(
                db,
                username=username,
                email=f"{username}@example.com",
                name=f"User {i}",
                role="member",
                actor=admin.id,
                password_hash=password_hash,
            )
            people.append({"id": member_id, "username": username})
    personal = int(crews * 0.8)
    crew_rows: list[dict[str, Any]] = []
    for i in range(crews):
        team = i >= personal or i >= members
        owner = people[i % members] if not team else rng.choice(people)
        backend = BACKENDS[i % len(BACKENDS)]
        crew = store.create_crew(
            name=f"Crew {i}",
            kind="team" if team else "personal",
            owner_id=owner["id"],
            profile_id=backend,
            max_per_owner=50,
        )
        row: dict[str, Any] = {
            "id": crew.id,
            "endpoint": crew.endpoint_id,
            "kind": crew.kind,
            "owner": owner["id"],
            "backend": backend,
            "name": sandbox_name(crew.id),
            "shared": [],
        }
        if team:
            for mate in rng.sample(people, TEAM_SHARE_SIZE):
                store.add_share(crew.id, "member", mate["id"], owner["id"])
                row["shared"].append(mate["id"])
        row["key"] = store.rotate_crew_key(crew.id)
        crew_rows.append(row)
    runner_crews = [c for c in crew_rows if c["backend"] == "runner"]
    runner_count = max(1, -(-len(runner_crews) // 200))
    runners: list[dict[str, Any]] = []
    for r in range(runner_count):
        token = store.create_registration_token(admin.id, (), 3600)
        runner, secret = store.register_runner(
            token,
            name=f"runner-{r:02d}",
            labels=(),
            capacity=RUNNER_CAPACITY,
            info={"agent": {"isolation": "container"}, "crews": {}},
        )
        runners.append({"id": runner.id, "token": secret, "crews": []})
    for index, crew_row in enumerate(runner_crews):
        runners[index % runner_count]["crews"].append(crew_row["id"])
        crew_row["runner"] = runners[index % runner_count]["id"]
    for runner_row in runners:
        held = {cid: {"state": "running", "detail": ""} for cid in runner_row["crews"]}
        store.runner_seen(runner_row["id"], {"agent": {"isolation": "container"}, "crews": held})
    for crew_row in crew_rows:
        sandbox: dict[str, Any]
        if crew_row["backend"] == "kubernetes":
            sandbox = {"backend": "kubernetes", "name": crew_row["name"]}
        elif crew_row["backend"] == "e2b":
            sandbox = {
                "backend": "e2b",
                "name": crew_row["name"],
                "sandbox_id": "sb" + crew_row["id"][2:],
                "domain": "e2b.app",
                "key": key_fingerprint(FAKE_E2B_KEY),
                "joined": True,
            }
        else:
            sandbox = {
                "backend": "runner",
                "runner_id": crew_row["runner"],
                "name": crew_row["name"],
            }
        store.update_crew(crew_row["id"], desired="running", state="starting", sandbox=sandbox)
    for person in people:
        session_id, session = store.create_web_session(person["id"], SESSION_SECONDS)
        person["session"] = session_id
        person["csrf"] = session.csrf
    tokens = {}
    for person in rng.sample(people, min(500, len(people))):
        _token, secret = store.create_api_token(person["id"], "load test")
        tokens[person["id"]] = secret
    store.close()
    manifest = {
        "members": people,
        "crews": crew_rows,
        "runners": runners,
        "api_tokens": tokens,
    }
    (home / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    return manifest
