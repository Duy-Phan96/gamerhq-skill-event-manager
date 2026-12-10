# Event Manager V2 architecture

## Authority and boundaries

An Event is the stable definition. `resourceKey = event:<id>` identifies its one
persistent user-facing area. Occurrences have `<event-id>:<UTC-start>` identities
and retain their own participants, attendance, lifecycle and voice mapping.
Discord is a Host-rendered view. The adapter binds a single managed channel/card
per Event and temporary voice resources per occurrence.

The Skill stores definitions in `event.v2:<id>`, occurrences in
`occurrence.v2:<id>:<start>`, and reminder reservations in
`reminder.v2:<id>:<start>:<member>`. All are scoped by the Host to `(guild, skill)`.
Atomic compare-and-set prevents stale writes and duplicate materialization/claims.
The Host checks both `storage.skill` and `storage.atomic` capabilities. No Skill
chooses another guild, database path or SQL query through this boundary.

The public atomic transaction compares Event/occurrence revisions and effect
claims before applying grouped changes. Edit history is archived under
`change.v2:<event>:<revision>` in the same transaction as the edit. Resource
reconciliation holds a durable per-Event effect claim, blocking configuration and
participation writes until it finishes. A crash leaves that claim visible for
trusted Host verification; it is never blindly cleared while an old worker might
still be active. Values retain the 64 KiB Host limit; history is never pruned.

The Host resources port reconciles one logical Event area/card, permitted members
and chat state, plus occurrence-scoped temporary voice. The Skill never receives
Discord objects. Host category/visibility/quota policy remains authoritative.

## Product semantics

Only `once` and `recurring` are primary event types. Recurrence selects at least
one Monday–Sunday weekday and repeats indefinitely from the configured first
date. Legacy finite-series end policies require explicit reconciliation; migration
must not silently extend them. Pause and delete stop future scheduling/delivery;
the original delete contract retains Discord areas. The additive, explicitly reviewed
`delete-retire.v1` contract retains database history, cancels invitations and open
occurrences, and requests retirement of native event areas through the Host's
identity-bound resource capability. Imported areas and previously deleted events
without an explicit retirement reason remain available for separate owner review.

Wall time is evaluated separately for each calendar date in an IANA zone.
Ambiguous times use fold 0; nonexistent times move to the first valid local
minute. Later dates retain the original configured wall time. Entire skipped
calendar dates produce no duplicate occurrence. Rolling horizon is 28 days,
bounded to 90 when explicitly requested, and does not scan from an old origin.

Event membership is separate from participation. New occurrences enroll the
owner and permanent members, subject to capacity. Membership edits update
eligible future rosters while retaining exceptions. Attendance starts empty and
is recorded at completion for occurrence participants.
Configuration edits preserve members and existing occurrence participants.
Removed future slots are cancelled with `schedule_changed`; restoring those
slots can reuse their identity and participant state. Explicit cancellation and
completed history are not silently resurrected.

Occurrence lifecycle is scheduled → active → completed, or scheduled/active →
cancelled. Terminal transitions cannot restart. Membership and lifecycle writes
require current revisions. A reminder claim is an at-most-once reservation, not
proof of delivery: a crash after claiming needs an explicit diagnostic/redrive
policy. No claim of exactly-once external messaging is made.

## Invitation expiry and migration

`create.v1`, `validate.v1` and `update.v1` accept an optional event-level
`invitationTtlHours` integer from 1 through 720. The default is 168 hours.
`get.v1.event` and validation return the effective value. Omitting it during
an edit retains the configured value. New invitations use the configured
lifetime at issuance. Changing the lifetime affects future invitations.

The Event stores invitee IDs and absolute UTC expiry seconds. A pending invite
is eligible while the clock is strictly before its deadline. Expired entries
disappear from reads immediately. Maintenance removes them and advances the
Event revision atomically, so a stale organizer form cannot reissue them.
An organizer can refresh and explicitly invite the player again. Reissue
requires fresh consent, and revocation removes the previous pending entry.

Records from earlier versions and V1 import retain their existing pending
invitees. The first successful scheduler maintenance, invitee read or response,
or organizer detail read or edit assigns missing deadlines using the effective
lifetime. This one-time grace period starts at that operation because legacy
records have no reliable issuance timestamp. The migration writes deadlines
atomically to the existing Event row and preserves the revision when it only
fills metadata. Restart reads the persisted deadlines. Membership, occurrence
history, and resource mappings are preserved.

The public member response uses the trusted Host actor and keeps the existing
`accepted`, `declined` and `resolved` states. New organizer-supplied roster
entries require consent, including through trusted actorless management calls.
Acceptance checks expiry again at transaction submission. The atomic write
checks the Event, resource effect claim, roster token and changed occurrence
rows, and applies membership and future enrollment together. Pending invitations
grant no private access. A previously excluded legacy participant must accept a
new invitation before a retained share code can register them.

Take a consistent backup before upgrade. A downgrade to 0.1.2 ignores stored
deadlines and can accept expired entries that have not been pruned. Avoid running
an older Skill against upgraded live storage. Restore the matching pre-upgrade
backup only through Host recovery after reviewing post-backup writes, or fix
forward when those writes must be retained. Older invitation behavior before
0.1.2 also carries private-access risks.

## V1 import

`migration.reconciliation_plan` consumes `event-manager-v1-export.1`, emitted by
the Host's read-only exporter. It preserves every source record and original ID,
maps one-time rows and series definitions, retains the full source snapshot and
hash, and flags orphan series, multiple channel candidates, visibility conflicts
and finite legacy end conditions. It never deletes a channel or permits cutover.

`import_v1.build_import` implements the portable transform. Its versioned
management API returns native definitions/occurrences, original-ID aliases and
every source row in all six tables. The Host companion verifies the source and
backup, validates selected Discord resources, and atomically commits these intents
with the legacy write barrier. Finite legacy policies and local start seconds are
retained; schedule conversion requires explicit confirmation. Rollback only
accepts unchanged imported state and verified external effects. No dual-write
bridge or second permanent Host V2 implementation is allowed.

## Event participation applications (Phase 3 draft)

Direct Join remains the omitted/default policy; opt-in is independent of
visibility. Native one-time Events can request private application decisions
through additive actor-bound management contracts. Accepted application,
permanent membership and the eligible occurrence roster commit atomically
through the existing revision, roster and effect-claim checks. Pending records
never grant resource access. Raw answers remain in the private application row
only while pending, then are redacted; no application answers are copied into
Event/occurrence state, public posts or change history. The existing scheduler
closes stale pending records. See [Phase 3 handoff](EVENT_APPLICATIONS_HANDOFF.md)
for unresolved recurrence semantics, Host integration, migration and rollback.


## Official event foundation (Phase 4, not public)

The existing Event record may carry an internal additive official marker. Its
assigned organizer is the existing ownerId. Internal reassignment uses the
existing atomic event/roster/effect checks and change history, never grants
membership. Normal automatic host transfer is blocked for official events with
remaining participants. Public authorization and paired Host API negotiation
are pending; no public route can create official records in this slice. See
[official event handoff](OFFICIAL_EVENTS_HANDOFF.md).


The paired official authority candidate adds no static capabilities. It consumes
an optional management actor policy from the Host context; old SDKs deny
privileged official operations. Trusted Host projections remain actorless,
member-private official lists are filtered and existing Phase 3 decision
operations require current official organizer authority in addition to the
existing owner-only domain check. No paired release approval.
