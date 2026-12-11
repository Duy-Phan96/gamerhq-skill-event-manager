# Event Experience Patch — isolated 0.1.9 candidate

Source [Host #503](https://github.com/Duy-Phan96/GamerHQ/issues/503), [Skill #24](https://github.com/Duy-Phan96/gamerhq-skill-event-manager/issues/24), [explicit authorization](https://github.com/Duy-Phan96/GamerHQ/issues/503#issuecomment-7635810678). Base exact qualified Phase5 #23 394c0c38e24f3621b37084c0041e18b16dac7d2d; actual accepted 0.1.8 lineage required before integration. Distinct version 0.1.9 in candidate only. Existing release branches, tags, packages, SDK/Progression and Host pins unchanged. No release or live approval.

## First slice: moderator lobby contract

New additive public management operations (trusted Host only):
- event-manager.lobby-list.v1, empty payload: lobbies of active public **nonofficial** events, earliest open occurrence; explicit field allowlist eventId, name, startAt, status, registered, capacity, eventRevision, occurrenceRevision. No member IDs, private data, invite code or resource identifiers.
- event-manager.lobby-close-preview.v1: eventId, startAt, eventRevision, occurrenceRevision, reason (1–300 chars). Returns allowlisted projection plus actorId, trimmed reason, retention statement. No mutation.
- event-manager.lobby-close-confirm.v1: preview object and confirmed=true. Fresh actor policy and equality with recomputed preview; revision, state, visibility, time, effect claim and audit CAS. Cancels only selected occurrence, keeps event/chat/other sessions/roster/history. Separate private moderation.v1 audit row atomically committed with occurrence transition. Stale/replay denied. No attendance/completion/XP grant. Host reconciles via existing authorized continuation; actual Host moderator reconcile routing still requires reviewed integration. Existing resource port retains occupied voice.
- Trusted invocation policy event-manager.lobby.moderate.v1, using Host-reviewed mapping; never accept client flags or delegate other actions. Missing port or invalid actor/guild deny. Existing admin/organizer APIs unchanged. Private/official scope stays separate pending review; this first contract intentionally excludes them even for admins. Old historical lobby panel not widened.

## Remaining work

Direct invitation chat-only entitlement with explicit issuance and migration policy (no silent grants to old pending invites), expiry/revoke/decline and durable notice claim/result; preserve RSVP/application/capacity/voice/XP. On-demand voice using existing effect claim and scheduler, accepted occurrence participation, safe empty grace/restart/recreate, preserve reminders, personal voice and history. Actual Host UI, authority/reconciliation, permission matrix and safe channel migration must use real reviewed public contracts. Exact post-Phase5 pair required, not the current RC24/0.1.8 pair.

## Verification

New offline regression tests prepared; not yet executed. Inherited qualification workflows contain exact 0.1.8 identity checks and immutable Phase5 Host fixture pins: rebind on this successor only before opening candidate PR, preserve all previous coverage, never weaken identity tests or change #23. No CI on this branch yet. Full Python 3.12/3.14 portable, conformance, packaging, pip check, actual paired wheel tests, two tenants, security/restart/race and Staging/rollback gates remain. No production, shared branch or external project change.
