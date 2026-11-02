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
- idempotent rolling materialization, retry-safe creation IDs and reminder claims;
- scoped public Skill storage with atomic writes and one shared scheduler job;
- versioned management collection APIs and declarative create/edit schema;
- read-only V1 reconciliation preserving all input state and references;
- package conformance, portability, domain, migration and lifecycle tests.

Not production ready: managed Discord chat/card/voice adapter, full legacy import
and single-authority cutover, owner/member Discord editor and complete web
participant/history controls are still required. Health intentionally reports
degraded. A package install does not imply Discord integration or live acceptance.

## Development

Install a reviewed SDK 0.3.x wheel first. Until that release exists, the candidate
SDK is pinned in `requirements-ci.txt` to the public Host contract commit.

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

Management UI Schema 1 uses SDK 0.3 collection revision, required-preview and
creation request ID bindings. Existing generic Host/Web renderers need those
additive fields before release. Weekday option values are decimal strings at
the UI boundary and normalized to integers in domain storage.

See [architecture](ARCHITECTURE.md), [roadmap](ROADMAP.md),
[release policy](RELEASE_POLICY.md) and [integration record](integration.json).
