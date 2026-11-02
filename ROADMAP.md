# Roadmap and active status

Status: preview implementation, not a production release.

Completed foundation: domain/config validation, weekday scheduling/DST,
occurrence participation/attendance/lifecycle, atomic scoped persistence,
management schema/APIs, lifecycle scheduler, V1 reconciliation and package gates.

Implemented across the coordinated branches: Host SDK atomic transactions and
managed resources (#173, merged), trusted Discord adapter, transactional six-table
import/authority cutover, complete schema-based Discord editor (#175), occurrence
participation/history Web UI (#66), and staged Host image updates/recovery (#174).
The portable suite has 39 passing tests. Inactive/deleted occurrence cleanup keeps
the persistent area and retires only Host-owned empty voice resources.

Remaining release gates in order:

1. Finish companion CI/merge and publish reviewed SDK/Skill artifacts with approved
   private-repository delivery to GamerHQ. No private wheel may be exposed publicly.
2. Verify combined installed-package lifecycle and six-table cutover with production-
   shaped anonymized staging data, followed by live Discord privacy/retry acceptance.
3. Provision an approved protected Host deployment worker/profile and rehearse
   successful update, failed health and conservative recovery in Docker staging.
4. Review live V1 ambiguities, channel mappings and backup evidence before enabling
   one authoritative Skill domain; verify rollback restrictions before approval.

Durable interrupted resource-effect claims fail closed and require verified Host
quiescence before recovery. Reminder reservation is not notification delivery;
invitation/reminder DM dispatch is not claimed as implemented.

Owner approval is required for final production rollout and destructive/high-
impact actions. No live acceptance has been performed in this implementation.
