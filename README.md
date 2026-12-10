# Event Manager Skill

Portable Event Manager V2 **preview** for Skill Runtime API 1 / SDK 0.3.x.
GamerHQ is the first reference customer. This package has no Discord.py or private
Host dependencies. Its independent entry point is `event-manager` in
`gamerhq.skills`.

Implemented:

- One-time Event and Recurring Event with seven independent weekdays;
- IANA local wall times, DST gap/overlap policy and schedule/next-occurrence preview;
- persistent logical Event identity and separate internal occurrences;
- revision-checked configuration and membership edits;
- occurrence-local participation, attendance and lifecycle;
- two- and four-week attendance planning with atomic saves and invitation consent;
- idempotent rolling materialization, retry-safe creation IDs and reminder claims;
- scoped public Skill storage with atomic writes and one shared scheduler job;
- versioned management collection APIs and declarative create/edit schema;
- read-only V1 reconciliation preserving all input state and references;
- package conformance, portability, domain, migration and lifecycle tests.

The candidate now consumes the public Host managed-resource port for one stable
chat/card and occurrence-scoped voice, supplies the six-table transactional import
plan, preserves finite V1 schedules, and exposes revision-safe occurrence editing.
The companion Host implements backup/freshness checks and an authority barrier.
Configuration/participation writes are serialized against resource effects, and
change history is archived in separate atomic storage rows.

The 0.1.2 prerelease is verified on GamerHQ staging. See the
[development handoff](DEVELOPMENT_HANDOFF.md) for the exact Host pin, artifact
verification, public contracts, migration constraints and remaining acceptance.
Interrupted resource effects fail closed for Host verification. Full manual
Discord acceptance and production rollout approval are still pending.

## Development

Follow [progressive enhancement](PROGRESSIVE_ENHANCEMENT.md): preserve working
behavior and established UX, extend incrementally, and regression-test existing flows.

Install the reviewed SDK 0.3.2 preview wheel pinned by SHA256 in
`requirements-ci.txt`. Portable tests consume that published SDK. The private
Host integration job keeps the released SDK installed and uses those same
published bytes in its container probe against the exact accepted Host source.
Preview package publication does not authorize a Gateway or production rollout.

```text
python -m pip install -r requirements-ci.txt
python -m pip install --no-deps -e .
python -m pytest -q
python -m pip check
python -m pip wheel . --no-deps --no-build-isolation --wheel-dir dist
```

Consumers must use the normal package allowlist, registry and lifecycle. No
runtime clone/install, special GamerHQ entry point or production SSH is provided.

## Public operations

`event-manager.{list,get,validate,create,update,delete-preview,delete,history}.v1`
are trusted Host Management APIs. Hosts must authorize the actor and guild before
invoking them. They are not browser-selected arbitrary contracts or untrusted
Skill-to-Skill management access.

`create.v1` requires a stable `requestId`; retries with the same draft return the
same Event. Reusing the key for different input conflicts. `update.v1` and
`delete.v1` require the current integer `revision`. Config fields are flat in
requests and `get.v1.event`; the stored definition keeps `config` separate from
membership, resource identity, revisions and history. Ordinary config changes
preserve membership. `validate.v1` returns a summary and next occurrence.
The 0.1.3 candidate adds optional `invitationTtlHours` to event create, update
and validation. See [invitation expiry and migration](ARCHITECTURE.md#invitation-expiry-and-migration)
for defaults, compatibility and rollback.

Management UI Schema 1 uses SDK 0.3 collection revision, required-preview and
creation request ID bindings. Existing generic Host/Web renderers need those
additive fields before release. Weekday option values are decimal strings at
the UI boundary and normalized to integers in domain storage.

See [architecture](ARCHITECTURE.md), [roadmap](ROADMAP.md),
[release policy](RELEASE_POLICY.md) and [integration record](integration.json).

Private CI also installs the actual built wheel into an immutable public Host
checkout, runs the Host's offline migration/resource/Discord-boundary tests and
builds/probes a network-isolated candidate image. Only public SDK entry points
connect the components. The private wheel stays in this repository's CI and
artifacts; no production credentials, private Host imports or Gateway are used.
Prerelease publication waits for this combined check. This evidence does not
establish GitHub release trust, VPS readiness or live Discord acceptance.

## Phase 3 draft — Event participation applications

See [Event Applications handoff](EVENT_APPLICATIONS_HANDOFF.md) for the proposed
native one-time application policy and seven additive actor-bound contracts.
The paired Host UI and notification behavior are not implemented here.
Direct Join, SDK pin, capabilities and package release are unchanged by this
feature branch; do not activate the new policy through an unpaired Host.
