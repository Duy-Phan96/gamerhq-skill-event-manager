# Roadmap and active status

Status: preview implementation, not a production release.

Completed foundation: domain/config validation, weekday scheduling/DST,
occurrence participation/attendance/lifecycle, atomic scoped persistence,
management schema/APIs, lifecycle scheduler, V1 reconciliation and package gates.

Next dependencies in order:

1. Review/release Host SDK 0.3 public atomic-storage and collection bindings.
2. Add Host-managed resource port with authorization, tenant/Skill scoping,
   safe permission policies, stable identity and retry/ambiguity handling.
3. Implement the V1 importer and switch one domain authority after verification.
4. Replace legacy Discord creation/editing and persistent event-area delivery.
5. Complete participant, invitation, occurrence history and resource web UX.
6. Publish trusted artifacts; Host-controlled staged update/deployment/rollback.
7. CI matrix, Docker staging, production-state inspection and live acceptance.

Owner approval is required for final production rollout and destructive/high-
impact actions. No live acceptance has been performed in this implementation.
