# Event Manager V2 architecture

## Authority and boundaries

An Event is the stable definition. `resourceKey = event:<id>` identifies its one
persistent user-facing area. Occurrences have `<event-id>:<UTC-start>` identities
and retain their own participants, attendance, lifecycle and voice mapping.
Discord is a Host-rendered view. A future adapter must bind a single managed
channel/card per Event and temporary voice resources per occurrence.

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
delete retains history and Discord resources for separate approved cleanup.

Wall time is evaluated separately for each calendar date in an IANA zone.
Ambiguous times use fold 0; nonexistent times move to the first valid local
minute. Later dates retain the original configured wall time. Entire skipped
calendar dates produce no duplicate occurrence. Rolling horizon is 28 days,
bounded to 90 when explicitly requested, and does not scan from an old origin.

Event membership is separate from participation. `autoEnroll` snapshots Event
membership only when a new occurrence is materialized. Attendance always starts
empty and is recorded only at completion for actual occurrence participants.
Configuration edits preserve members and existing occurrence participants.
Removed future slots are cancelled with `schedule_changed`; restoring those
slots can reuse their identity and participant state. Explicit cancellation and
completed history are not silently resurrected.

Occurrence lifecycle is scheduled → active → completed, or scheduled/active →
cancelled. Terminal transitions cannot restart. Membership and lifecycle writes
require current revisions. A reminder claim is an at-most-once reservation, not
proof of delivery: a crash after claiming needs an explicit diagnostic/redrive
policy. No claim of exactly-once external messaging is made.

## Migration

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
