# Roadmap and active status

Status: 0.1.2 is a verified staging prerelease. The
[development handoff](DEVELOPMENT_HANDOFF.md) records the current release,
integration evidence and remaining manual acceptance.

Completed foundation: domain/config validation, weekday scheduling/DST,
occurrence participation/attendance/lifecycle, atomic scoped persistence,
management schema/APIs, lifecycle scheduler, V1 reconciliation and package gates.

Implemented across the coordinated branches: Host SDK atomic transactions and
managed resources (#173, merged), trusted Discord adapter, transactional six-table
import/authority cutover, complete schema-based Discord editor (#175), occurrence
participation/history Web UI (#66), and staged Host image updates/recovery (#174).
Inactive/deleted occurrence cleanup keeps
the persistent area and retires only Host-owned empty voice resources.

Remaining release gates in order:

1. Complete manual Discord acceptance for attendance planning, consent, private
   access, legacy cards and voice lifecycle.
2. Verify the six-table cutover with production-shaped anonymized staging data.
3. Review live V1 ambiguities, channel mappings and backup evidence before enabling
   one authoritative Skill domain; verify rollback restrictions before approval.

Durable interrupted resource-effect claims fail closed and require verified Host
quiescence before recovery. Reminder reservation is not notification delivery;
invitation/reminder DM dispatch is not claimed as implemented.

Owner approval is required for final production rollout and destructive/high-
impact actions.

## Launch blocker #15 — Event departure

The candidate tracks enrollment order, separates one-time full departure from recurring session opt-out, transfers ownership atomically, and tombstones empty events. The candidate requests explicit area retirement through the proposed Host port in GamerHQ PR #388, retains a retryable tombstone and fails visibly if the port is unavailable. The reviewed public SDK contract, compatible Host integration, release pin and live effective-permission acceptance must follow before release. Legacy enrollment chronology is unknown and uses deterministic ID fallback. Do not mark the blocker complete on domain tests alone.

## Three-day cleanup

One-time events expire 72 hours after their scheduled end (scheduler cadence five minutes). Terminal occurrence history remains; expired logical events leave active listings and request scoped Host retirement. Recurring series are not deleted after an individual occurrence. Empty events still retire immediately. Imported/unverified Discord resources require separate owner review; no automatic deletion based on names.

## Phase 3 — optional event participation applications (#18)

Draft native one-time application domain, separate from Event Team applications.
See [phase handoff](EVENT_APPLICATIONS_HANDOFF.md) for private data boundaries,
public contract proposal, recurring-scope decision, Host adapter, test and
rollback gates. No deployment or release approval.


## Phase 4 — Official Events (Host #459/#463)

Internal canonical classification and revision-checked organizer assignment
foundation in development. No public activation or new management contract.
See [official event handoff](OFFICIAL_EVENTS_HANDOFF.md) for trusted authority,
compatibility, Host adapter and release gates.

Paired official management source contracts added; Host SDK release and
Event Builder/dashboard adapter, exact paired integration and live acceptance
remain pending. No new user commands or deployment.

## Phase 5 — confirmed event completion evidence

Unreleased isolated 0.1.8 candidate based on published 0.1.7, coordinated by Host #458. See [completion contract handoff](COMPLETION_EVIDENCE_HANDOFF.md). No XP writes, no automatic award from lifecycle or registration, no new SDK capability. Host confirmation UI and durable delivery binding, owner policy review and exact paired acceptance remain required.


## Event Experience Patch (Host #503 / Skill #24)

Owner authorized isolated cross-repository successor preparation only. Phase5 0.1.8 first; exact qualified source 394c0c38e24f3621b37084c0041e18b16dac7d2d, no shared branch or release changes. Candidate 0.1.9: redacted public nonofficial lobby moderation contracts prepared; direct invite chat entitlement, notification claims, on-demand voice and actual Host integration pending. See [handoff](EVENT_EXPERIENCE_HANDOFF.md). No release, live ACL migration or deployment approval. Preserve earlier evidence and all existing APIs.
