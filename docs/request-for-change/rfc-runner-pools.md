---
title: Runner pools -- shared, balanced compute for every session, as an extension of Session Environments
status: in-progress
author: kyonz, with Claude
created: 2026-12-11
last-audited: 2026-12-11
audited-at: a4846101b5
doc-pr: null
implementation-prs: []
tracking-issues: []
supersedes: []
superseded-by: []
---

# RFC: Runner pools and runner profiles

- Status: `in-progress`. Phase 1 (section 8) is built in the pull request that
  carries this document; nothing of it is on main at `a4846101b5`. Phases 2 to 4
  are proposals.
- Code read at `a4846101b5`. Code is cited by symbol name.
- Gated by the Session Environments developer flag (`KIROCREW_DEV_MODE`,
  `session_environment.session_environments_enabled`) and shown by the
  `mc-preview-session-environments` Feature Preview. With either off, nothing in
  this document changes what a gateway does.

## 1. Summary

Session Environments let one chat run its workspace tools on a remote machine
(a Coder workspace, a Fly.io Sprite or a boxd machine) while the conversation,
memory, approvals and the tool gate stay on the gateway. Today the operator
picks one environment profile per chat, by hand, and every chat that names that
profile gets its own machine from it with no limit and no view of who else is
using it.

This RFC adds three things on top, without changing what a placed session is:

1. **Runners**: a saved environment profile with a **capacity** (how many
   sessions may run on it at once) and a **weight**.
2. **Runner pools**: named groups of runners that **many people share**, each
   with an optional **member list** and **per-person cap**.
3. **Runner profiles**: an ordered list of **rules** over pools, each with a
   **balancing strategy** and a **spill threshold**, plus what to do when every
   pool is busy (**refuse** or **wait**). "Use the GPU pool; if it is busy, use
   the CPU pool instead" is one profile with two rules. Anyone admitted to a
   Shared Crew may author **personal** profiles; shared profiles serve everyone.

A chat bound to a runner profile is **placed at its first start** onto a
concrete runner by current load, and its choice row is rewritten to name that
runner. From then on it is an ordinary Session Environments session pinned to
that machine, so launch, browse, retention, health and the move guard run
unchanged. Capacity is held as a **lease** in a durable ledger for as long as the
session's runtime lives, and released when it ends.

The result: a gateway stops being "one person, one machine". The engine stays
on the gateway, but every build, test and command of every person's chats runs
on pooled compute that the operator sizes, shares and balances.

## 2. Motivation

### 2.1 What a single instance cannot do

- **One machine's CPU and disk run everyone's commands.** With Session
  Environments off, every `execute_bash` of every chat runs on the gateway host.
  A Shared Crew of five people running test suites on one laptop is the common
  failure.
- **Session Environments place by hand, without limits.** A profile is a
  template, not a quota: ten chats on profile `big` start ten workspaces. There is
  no way to say "at most four of these at once", "Alice may hold at most two" or
  "when the fast machines are busy, use the slow ones".
- **No sharing model.** Profiles live in the owner's `config.json`. A teammate
  cannot express a preference ("my chats go to the GPU pool first") without
  changing the owner's settings for everyone.
- **No view of load.** Settings lists workspaces, not who is using which machine
  or how full a class of machines is.

### 2.2 What people asked for

From the project thread that started this work: "every thread can run in a pool
of compute for multiple users who can leverage the same runner architecture.
There will be profiles of what runners to use and we can allow people to build
profiles to balance between them, i.e. if this is used use this one instead ...
We want to be able to out-scale a single instance for a user and allow the
runner pools to be shared between many users."

## 3. Terminology

| Term | Meaning |
|---|---|
| Environment profile | A saved `session_environments` profile (Coder, Sprites, boxd). Unchanged. |
| Runner | One environment profile inside a pool, with `capacity` and `weight`. |
| Runner pool | A named set of runners, `members` and `max_per_person`. |
| Runner profile | Ordered rules `{pool, strategy, spill_at}` plus `when_full`/`wait_secs`; shared or personal. |
| Placement | Choosing a runner for a chat at its first start, and pinning the chat to it. |
| Lease | One placed root session holding one slot of one runner, with its live holders. |
| Person | A Shared Crew principal id (`shared_crew.contracts.Principal.id`). |

"Pool" is deliberately always qualified as "runner pool": `session.pool_size`
is the unrelated warm session pool ([rfc-adaptive-warm-pool](rfc-adaptive-warm-pool.md)).

## 4. Goals and non-goals

### Goals

- G1. A chat can be bound to a runner profile instead of one environment
  profile, from the picker or by a default, and is placed by load.
- G2. Fallback and balancing are data: rules in order, four strategies, a spill
  threshold, a wait-or-refuse policy.
- G3. Pools are shared across every person a gateway admits, with per-pool
  member lists and per-person caps, and every lease is charged to a person.
- G4. A placed session never moves: its files live on its runner.
- G5. Capacity is never leaked by a crash, a failed start or a dead gateway.
- G6. Nothing changes with the developer flag off, and nothing downstream of
  placement (launch, browse, retention, the tool fence) changes at all.
- G7. The ledger's shape already carries what a multi-gateway ledger needs, so
  Phase 3 is not a migration.

### Non-goals

- N1. Running the agent engine off the gateway. The engine stays where the
  memory, approvals and the tool gate are (providers.md, "Placement and the tool
  fence"). Phase 4 proposes peer crews as runners for that axis instead.
- N2. Autoscaling providers. A runner's capacity is the operator's number; a
  later phase may grow it, this one never creates compute that a start did not ask for.
- N3. Moving a running or placed session to another runner.
- N4. New sharing permissions. Everyone the gateway admits already passes the
  owner dashboard gate (`shared_crew.teammate_access`); this RFC adds ownership
  of personal profiles inside that gate, not a role system.

## 5. Design

### 5.1 Data model and storage

`<data home>/runners/catalog.json` (owner-only, atomic, lock-serialized), owned
by `runner_pools.catalog`:

```json
{
  "version": 1,
  "pools": [
    {"id": "gpu", "name": "GPU", "description": "",
     "runners": [{"profile": "gpu-a", "capacity": 2, "weight": 1, "kind": "environment"}],
     "max_per_person": 1, "members": []},
    {"id": "cpu", "name": "CPU",
     "runners": [{"profile": "boxd-4", "capacity": 8, "weight": 3},
                 {"profile": "sprite-std", "capacity": 8, "weight": 1}],
     "max_per_person": 0, "members": []}
  ],
  "profiles": [
    {"id": "team", "name": "Team default", "owner": "",
     "rules": [{"pool": "gpu", "strategy": "least_loaded", "spill_at": 100},
               {"pool": "cpu", "strategy": "weighted", "spill_at": 100}],
     "when_full": "wait", "wait_secs": 120}
  ],
  "default_profile": "team"
}
```

Why not `config.json`: a personal runner profile belongs to the person who
wrote it, and `config.json` is the machine owner's settings with its own
change-card, applier and watcher machinery (config.md). The catalog holds no
credential: a runner names an environment profile by id, and the environment
profile names its credential by vault secret name, as before.

Validation follows the `config.session_environments` split: strict on write
(`validate_catalog`, a 400 naming the field), lenient on read (`load_catalog`,
dropping only the invalid entry). Bounds: 32 pools, 128 profiles, 32 runners per
pool, 8 rules per profile, 256 members per pool, capacity 1-1024, weight 1-100,
`wait_secs` up to 1800.

Two reference rules keep the catalog honest without coupling it to Settings:

- A NEW runner must name a saved environment profile; one saved earlier may
  outlive its environment (the planner reports it `no_environment`), so removing
  an environment never blocks an unrelated catalog save.
- A NEW runner profile may not reuse an environment profile's id, because the
  chat picker offers both by bare id.

### 5.2 The placement decision

`runner_pools.planner.plan` is pure: catalog, ledger state, person and saved
environment ids in, a `Plan` with a per-rule trace out. Rules are tried in
order; the first that places wins.

| Step outcome | When |
|---|---|
| `pool_missing` | The rule names a pool that is not saved (a hand edit). |
| `not_member` | The pool has a member list without this person. |
| `person_cap` | The person already holds `max_per_person` leases in the pool. |
| `spill` | The pool is below capacity but at or over `spill_at` percent. |
| `no_environment` | No runner of the pool names a saved environment. |
| `pool_full` | Every usable runner is at capacity. |
| `placed` | The rule's strategy picked a runner. |

Strategies, among runners with a free slot:

- `least_loaded` (default): lowest load/capacity, ties in list order.
- `first_free`: list order; fills runner 1 before runner 2 (cost-ordered pools).
- `round_robin`: the next free runner after the pool's cursor, stored in the ledger.
- `weighted`: random, weighted by `weight x free slots`, so a runner's share
  shrinks as it fills; the random source is injected for tests.

`spill_at` makes "prefer this pool but keep headroom" expressible: a rule with
`spill_at: 75` moves on to the next rule once its pool is three-quarters full,
leaving the last quarter to profiles that name only that pool.

The same planner runs under the ledger lock at launch and unlocked for the
preview route, so "where would my next chat go?" and what actually happens agree
for the same state.

### 5.3 Lifecycle of a placed chat

```
picker / default            first start                       runtime end
      |                          |                                  |
choice row:              plan under ledger lock            forget_remote_workspace
 provider=runner_profile  -> lease(owner=session)           (same owner check)
 configuration=<rp id>    -> row := provider=<coder|..>     -> release holder
 person=<creator>            configuration=<env id>          -> lease ends with
                             pool, runner_profile, person       its last holder
                          -> prepare_vm_session / Coder
                             exactly as before
```

1. **Choosing.** `api_chat_slot_environment_put` accepts a runner profile id the
   chat's creator may use, and writes the row with provider `runner_profile`
   and `person` = the chat's recorded creator (`shared_crew.attribution`), else
   the caller. `apply_default_environment` uses the catalog's `default_profile`
   when no environment default is set, charged the same way.
2. **First start.** `coder.session_launch.prepare_for_session` sees
   `runner_profile`, calls `runner_pools.orchestrator.place_session`, which plans
   and takes the lease in one locked transaction, then rewrites the row to the
   chosen environment profile and provider, keeping the placement keys. A failure
   to write the row releases the lease.
3. **Waiting.** A profile with `when_full: wait` polls every two seconds up to
   `wait_secs`, reporting start stage `waiting_for_runner`, which the chat's start
   steps show only to a start that waited. The session-start timeout still bounds
   the whole start.
4. **Later starts.** A placed row re-takes its runner's lease
   (`admit_placed_session`). If the runner is full, it waits or refuses by its
   profile's `when_full`, and the message says why it cannot move: its files are
   there. A runner removed from its pool has no capacity to hold and admits.
5. **Subagents** share their root's workspace (`owner_key`), so they **join** the
   root's lease as extra holders instead of taking a slot; the lease ends with
   its last holder, so a root whose runtime ended while a child still works keeps
   the runner counted.
6. **Ending.** `session_environment.forget_remote_workspace` releases the
   runtime's hold under the same owner check that keeps a replacement runtime's
   entry, off the event loop. A start that fails after taking a lease releases it
   in `prepare_for_session`, shielded from cancellation.

### 5.4 The lease ledger

`<data home>/runners/leases.json`, owned by `runner_pools.ledger`, one exclusive
lock for every mutation.

```json
{"version": 1,
 "leases": {"dashboard:abc": {"pool": "cpu", "runner": "boxd-4", "person": "p_alice",
   "profile": "team", "holders": ["dashboard:abc"], "acquired_at": 1765489000.0,
   "renewed_at": 1765489000.0, "host": "build-01", "pid": 4242, "boot": "9f.."}},
 "cursors": {"cpu": 1}}
```

Crash safety (G5):

- A lease written by another process on this host is dropped on the next locked
  read once its pid is gone (`platform_compat.pid_exists`, never `os.kill(pid, 0)`).
- A lease of another host is dropped once `renewed_at` is older than
  `FOREIGN_LEASE_TTL_SECS` (15 minutes). This process renews its own leases on
  every locked write. Phase 3 adds a periodic renewal for a ledger shared between
  gateways.
- An unreadable ledger reads as empty. That frees capacity early; it never moves
  a session, because the choice row, not the ledger, names the runner.

### 5.5 Multi-user sharing and fairness

- **Identity.** A lease is charged to the chat's creator, recorded once on the
  session's metadata line by Shared Crew attribution. A chat with no recorded
  creator is charged to nobody, which only a pool with no member list and no
  per-person cap admits.
- **Visibility.** Everyone sees every pool and its load (the point of a shared
  pool is to see it is busy), shared profiles, and their own personal profiles.
  The leases list names runner, pool and person, never a transcript.
- **Authorship.** Any admitted person may create a personal profile, and edit or
  delete only their own. Shared profiles and pools are edited by anyone who
  passes the owner dashboard gate, as every other setting is today
  ([shared-crew](../system-specs/modules/shared-crew.md), "Every authorized
  collaborator has the same application rights").
- **Fairness.** `max_per_person` is a hard per-pool cap. Combined with
  `spill_at`, an operator can reserve headroom ("the last two GPU slots are only
  for profiles that name nothing else"). Queue-order fairness across waiting
  starts is Phase 2.

### 5.6 API

All routes pass `require_owner_dashboard_request`, are labelled `unstable` in
`dashboard.route_access`, report `{"enabled": false}` / 409 `feature_off` with the
developer flag off, and audit each write in the SEL under the action name.

| Route | Action | Does |
|---|---|---|
| `GET /api/runners` | `runners.read` | Pools with live load per runner, the caller's profiles, picker rows with their next placement, default, environments, leases. |
| `PUT /api/runners/pools` | `runners.pools_write` | Replace every pool and, when given, `default_profile`. |
| `PUT /api/runners/profiles/{profile}` | `runners.profile_write` | Create or replace one profile; `shared` chooses shared or personal. 403 `not_yours` on someone else's personal profile. |
| `DELETE /api/runners/profiles/{profile}` | `runners.profile_delete` | Delete one profile (a default naming it is cleared). |
| `POST /api/runners/plan` | `runners.plan` | Preview the caller's next placement, rule by rule. Takes nothing. |

The chat environment GET adds `placement` (`pool`, `runner_profile`, `person`)
for a placed chat, and its `profiles` list gains rows with provider
`runner_profile`, `capacity`, `load` and `next` (the plan).

### 5.7 UI

Settings > Session Environments gains a **Runner pools** card, behind the same
Feature Preview: pools with a load bar per pool and per runner, their runners
(environment, capacity, weight), per-person limit and members; the default
runner profile; runner profiles with their rules (pool, balancing, spill at),
the full-pool policy, Save, Delete and **Preview placement**, which shows the
plan's steps; and the active leases. The chat environment picker lists runner
profiles beside environment profiles. The start steps show "Waiting for a
runner" only for a start that waited.

### 5.8 Security

- No new credential and no new credential path: a runner names an environment
  profile id; the environment's own credential rules are unchanged.
- Both files are owner-only, written atomically under an exclusive lock, and live
  under the data home like `coder/session-choices.json`, read by the gateway only.
- The choice row's new keys are bounded (three keys, 256 characters each,
  refused otherwise), and `resolve_choice` still validates provider and
  configuration exactly as before; a row this build cannot read still refuses
  rather than reading as local.
- An unplaced `runner_profile` row reads as remote, so the local-only tool
  fence (`refuse_local_only_tool`) holds before the first start too.
- A subagent of an unplaced parent is refused rather than placed on its own.
- Placement can only choose environments the operator already saved; a personal
  profile can only reach pools the person is a member of.

### 5.9 Failure modes

| Failure | Behaviour |
|---|---|
| Catalog unreadable or invalid JSON | Reads as empty; picker offers no runner profile; placed chats keep running where they are. |
| Runner profile deleted before first start | Start refuses: "no longer saved; choose this chat's environment again". |
| Pool deleted after placement | The placed chat restarts on its runner without a capacity check. |
| Environment deleted after placement | Unchanged Session Environments behaviour: the start refuses as not configured. |
| Gateway crash with leases held | Swept on the next locked read once the pid is gone. |
| Row write fails after the lease | Lease released before the error propagates. |
| Start cancelled while waiting | No lease was taken; nothing to release. |

## 6. Alternatives considered

- **Put pools and profiles in `config.json`.** Rejected: personal profiles
  belong to people, not to the machine owner, and `config.json` writes go through
  change cards and hot appliers built for owner settings.
- **Choose the runner at choice time.** Rejected: a chat chosen at 9:00 and
  first used at 14:00 would be placed by 9:00's load. Placement at first start
  uses the load that matters.
- **Move a placed session to a free runner.** Rejected (N3): its workspace files,
  git state and any running processes live on the runner; moving would silently
  hand the agent an empty workspace, which `mark_workspace_recreated` exists to
  flag as an exception, not a policy.
- **Count capacity in provisioned machines rather than live runtimes.** Rejected
  for Phase 1: an idle chat's hibernated Sprite or stopped workspace costs little
  and holds no CPU. Live runtimes are what contend. Phase 2 can add a separate
  `max_placed` per runner for disk-bound providers.
- **A central scheduler process.** Rejected: the gateway already serializes
  starts per session; a locked file ledger has no new process to supervise and
  its shape carries over to a shared backend (Phase 3).

## 7. Compatibility

- With the developer flag off: no row is placed (`resolve_choice` returns None
  for every row), no lease is taken, routes report `feature_off`, the picker adds
  nothing. A stored `runner_profile` row resumes as before once the flag returns.
- Existing rows, profiles and workspaces are untouched. `CHOICE_PROVIDERS` gains
  `runner_profile`, which no older build writes.
- An older dashboard tab ignores the new `placement` field and the new picker
  rows' extra fields; it shows a runner profile with the generic cloud mark.
- `START_STAGES` gains `waiting_for_runner` between `checking` and
  `provisioning`; an older tab renders an unknown stage as `checking`.

## 8. Rollout

### Phase 1 (this pull request)

Catalog, planner, ledger, orchestrator, routes, picker and default integration,
the Settings card, 12-language strings, and tests:
`test/test_runner_pools.py` (catalog, every strategy and skip reason, ledger
holders and sweeps, placement, waiting with an injected clock, pinning,
subagents, release through the runtime-end hook, the flag-off read) and
`test/test_runner_pools_routes.py` (overview per person, personal-profile
ownership, reference checks, plan preview, feature-off, picker choice charged to
the creator, default placement), and `RunnerPoolsCard.test.tsx`.

### Phase 2: fairness and visibility

- A FIFO wait queue per pool so waiting starts are admitted in arrival order,
  with a per-person share of the queue.
- `max_placed` per runner for providers whose cost is disk, not CPU.
- A per-pool usage history (lease-seconds per person) on the People page.
- Pool-level `when_full` overrides and a "notify me when a runner frees" chip.

### Phase 3: a ledger shared by several gateways

The lease already carries `host`, `pid`, `boot` and `renewed_at`. A `LeaseStore`
seam behind `LeaseLedger` with a second backend (one gateway hosting the ledger
over the instances tunnel, `/api/runners/leases` with a pool token) lets several
gateways, each serving its own people, share one pool's capacity. Adds a renewal
tick and fencing tokens so a partitioned gateway's stale writes are refused.

### Phase 4: peer crews as runners

`kind: "crew"` runners name a connected remote crew. Placement dispatches the
chat to the peer the way "New chat on crew" does today
(`PREVIEW_REMOTE_CREW_CHAT`), so the engine, not only the workspace, runs off
the gateway: the axis N1 leaves out. Needs a peer admission handshake that
reports the peer's free slots, which `rfc-conductor-remote-dispatch` already
sketches for conductor workers.

## 9. Open questions

1. Should a personal runner profile be choosable as a person's own default for
   their new chats, overriding the shared default? (Proposed: yes, Phase 2, stored
   per person, not in the catalog.)
2. Should pool and shared-profile edits be held to the host owner only, like
   admission settings, once roles exist? Today they follow the Shared Crew rule
   that every admitted person has the owner's rights.
3. Is `least_loaded` the right default strategy, or should a new rule default to
   `first_free` to minimise the number of machines kept warm?
4. For waiting starts, should the wait also be visible to the person as a
   position in a queue (Phase 2), or is the elapsed timer enough?

## 10. Testing and verification

- Unit and route tests as listed in Phase 1; every wait uses an injected clock
  and sleep, every random choice an injected source.
- The existing Session Environments suites (`test_coder_session_launch`,
  `test_session_environment_handlers`, `test_default_session_environment`,
  `test_eager_spawn_session_environment`, the VM-provider and connected-computer
  suites) pass unchanged except the two pins that enumerate `CHOICE_PROVIDERS`.
- Real-machine verification needs a live provider account (Coder, Sprites or
  boxd); the pull request records whether it was done.
