"""Runner pools: shared, balanced placement for Session Environments.

A *runner* is one saved Session Environment profile (Coder, Sprites or boxd)
with a capacity: how many sessions may run on it at once. A *runner pool* groups
runners that many people may share, with an optional per-person cap and member
list. A *runner profile* is an ordered list of rules over pools, each naming how
to balance inside its pool and how full the pool may get before the next rule is
tried, so "use this one, and when it is busy use that one instead" is a profile.

A chat bound to a runner profile is placed on a concrete environment profile at
its first start (:mod:`.orchestrator`), and its choice row is rewritten to name
that profile, so every Session Environments path downstream (launch, browse,
retention, the move guard) runs unchanged. Capacity is held as a lease in a
durable ledger (:mod:`.ledger`) for as long as the session's runtime lives.

Owners:

* :mod:`.catalog` -- the persisted pools and profiles, their validation and store;
* :mod:`.ledger` -- leases, per-runner and per-person load, crash recovery;
* :mod:`.planner` -- the pure placement decision and its explanation;
* :mod:`.orchestrator` -- the launch-path seam: place, re-admit, release.

Everything is behind the Session Environments developer flag
(``session_environment.session_environments_enabled``): with it off no row is
placed, no lease is taken and the routes report the feature off. Spec:
``docs/system-specs/modules/providers.md`` ("Runner pools and runner profiles");
design: ``docs/request-for-change/rfc-runner-pools.md``.
"""
