# Changelog

## 0.1.17 — Last date for recurring events

- GamerHQ #152: recurring events accept an optional `lastDate` (`YYYY-MM-DD`, empty = no end). No session is planned after that day, later planned sessions are cancelled when the date is moved forward, and the event closes 72 hours after its final session like a one-time event; history stays. Events without a last date keep their exact stored configuration. An update that does not mention `lastDate` keeps it, so an older Host cannot remove it by accident.
- Rollback: 0.1.16 does not know the field. Clear the last date of every event before going back to an older version.

## 0.1.16 — Add players directly, join again after leaving permanently

- GamerHQ #551: `validate`, `create` and `update` accept an optional boolean `directMembers`. When the host or an authorized event manager sets it, new entries in `members` become members at once, including planned sessions and chat access. Without the flag, without that authority, for imported events and where players must apply, new entries stay invitations exactly as before. Capacity and revision checks are unchanged. Invitations and their contracts stay for compatibility. No storage or capability change; Hosts detect the option by version 0.1.16.
- Fix: a member who left a public recurring event permanently and pressed **Join** again was told they joined all upcoming sessions, but stayed missing from every session already planned (up to 28 days). Their own Join now takes back that opt-out. Removed legacy participants still need a new invitation. No contract, storage or capability change.

## 0.1.15 — Say Thanks in fixed meeting places

- Owner 2026-12-22: events that meet in an existing voice channel (Host fixed meeting place, e.g. Chill Lounge) count Say Thanks presence there. `appreciation-authorities.v1` accepts an optional `places` map (`{eventId: channelId}`) and returns `fixedPlace` per occurrence; `appreciation-presence.v1` accepts an optional boolean `fixedPlace`. Such events do not need the temporary event voice. Eligibility (event members and session participants), thresholds and storage are unchanged. Calls without the new fields behave exactly as before.

## 0.1.14 — Join once for recurring events

- Owner 2026-12-22: **Join** on an active public recurring event with direct join makes the member a permanent event member, so every upcoming session lists them (existing auto-enrollment). **Leave** still skips only the next session; **Leave Event Permanently** (`leave-series`) ends the membership. One-time, private and application events keep the per-session join. Full events/sessions answer with a member-facing message. No contract, storage prefix or capability change.

## 0.1.13 — Say Thanks (GamerHQ #511 R3/R4)

- Add seven trusted Host-only contracts `event-manager.appreciation-{authorities,presence,candidates,accept,pending,ack,stats}.v1`. Every call with an actor is rejected; the Host must deny the namespace on the Web transport.
- Presence is counted per scheduled occurrence inside the current event-scoped voice channel, from Host-confirmed segments of at most 60 seconds (`presence.v1:<event>:<start>:<member>`).
- Say Thanks: giver needs 60 confirmed minutes, recipient any confirmed presence in the same occurrence; available until 2 hours after the scheduled end; cancelled sessions excluded; one thanks per giver, recipient and occurrence. Receipts, counters and the delivery outbox commit in one atomic transaction per recipient.
- Private counters: given, received, distinct recipients, distinct givers.
- No XP in this Skill: the Host forwards committed receipts to Progression 0.4.0 and acknowledges only verified terminal results.
- Supersedes the unregistered #511 foundation drafts (#29–#36), rebuilt on 0.1.12 event-scoped voice. Existing contracts, storage prefixes and capabilities unchanged.

## 0.1.12 — candidate

- Add a trusted Host-only event voice retirement operation for verified last departure. Preserve the existing per-event claim and resource port; stale/occupied/uncertain rooms retain scheduler recovery. No event, attendance, reminder, XP, storage prefix or SDK capability change. Exact paired CI and protected release approval remain required.

## 0.1.11 — Event-scoped temporary voice candidate

- Add a schedule-independent event-scoped temporary voice contract while retaining the legacy occurrence contract and resource identities.
- Enable voice in new drafts, keep saved disabled settings and reminders independent, enforce current eligible membership and owned-room reconciliation.
- Preserve attendance/XP and event chat data; occupied and uncertain legacy resources must not be deleted or duplicated.
- Unpublished candidate; exact paired CI, operational restore/rollback and separate release approval remain required.

## 0.1.10 — RC26 management transport correction candidate

- Accept the SDK's read-only Mapping request and nested moderator closure proof in lobby moderation, direct invitation notification, voice join and reminder reservation. Preserve exact request fields, actor/tenant authority, revision checks and atomic effect guards.
- Exercise the actual SDK registry/router and registered handlers for all affected operations, plus an installed-wheel Host runtime moderator acceptance fixture with synthetic isolated tenants.
- No new capability, storage migration, SDK version, or authorization expansion. Publication and Staging/Production activation remain separately gated (Host #503).

## 0.1.9 — Event Experience Patch

- Add public nonofficial lobby moderation, direct invitation chat entitlement and notification receipts, on-demand occurrence voice and reminder reservations. Released independently; RC26 live acceptance exposed the immutable management request incompatibility corrected above.

## 0.1.8 — Unreleased Phase 5 completion evidence candidate

- Capture native lifecycle host/classification/timestamps, explicit host attestation and durable pending receipt/acknowledgement. No automatic XP or registration-based awards, no new capability or scheduler. Host connection and owner acceptance remain pending.

## 0.1.7 — RC21 qualification candidate

- Add official event classification, authorized organizer management and reviewed reassignment.
- Require fresh actor-bound Host authority for official operations; missing authority denies.
- Preserve existing ordinary event applications, privacy, history and Runtime API 1.
- Pair with published checksum-pinned SDK 0.3.3 and exact Host #469 candidate.
- Offline candidate only until paired CI, independent release and approved live acceptance.

## 0.1.6 — RC20 qualification candidate

- Add optional native one-time event applications with private, bounded questions,
  revision-checked decisions and atomic admission; Direct Join remains default.
- Redact answers after decisions/withdrawal/stale closure; preserve status.
- Reuse the existing editor's describe/validate/create/update/get flow, expose
  optional policy metadata, and enforce the same policy during preview/save.
- Durable best-effort decision notification claim/result on the existing
  application row; no automatic ambiguous resend, no new scheduler or queue.
- Additive actor-bound management contracts; paired Host UI and notification
  delivery prepared in Host #457; recurring/imported events remain Direct Join.
- Owner approved the bounded product scope. Exact paired qualification pending;
  no publication, live migration or deployment authorized.

## 0.1.5 — explicit event cleanup candidate

- Add an explicitly reviewed whole-event deletion contract that retires native event areas and cancels outstanding invitations and sessions. The original delete contract retains its old chat-retention behavior for older consumers.
- Add revision-bound retained-native cleanup contracts for trusted Host administration. Never automatically delete historical retained areas or imported channels.
- Requires a paired Host adapter with accurate destructive confirmation and administrator authorization. SDK 0.3.2 and existing capabilities remain unchanged.

## 0.1.4 — departure and lifecycle candidate

- Persist enrollment order and transfer hosting atomically on full departure.
- One-time Leave removes participation and membership; recurring session opt-out
  remains distinct from full departure. Empty events stop immediately.
- Retire verified native Event Manager areas through the optional Host retirement
  port; missing or uncertain retirement remains a retryable synchronization issue.
- Expire finished one-time events after 72 hours; retain occurrence history and
  preserve recurring series. Reject stale session controls.
- Requires the compatible reviewed Host adapter for complete resource cleanup.
  SDK 0.3.2 documents the optional retirement extension; old SDK 0.3.0 remains
  covered for portable domain compatibility. Release CI must use published
  checksum-pinned SDK bytes, not a locally built candidate.

## 0.1.3 — release candidate

- Expire pending invitations after a configurable lifetime of 1–720 hours
  (default 168). Migrate existing pending invitations with a durable grace
  period, and preserve the existing v1 consent response states.
- Revalidate expiry, membership capacity and roster state during acceptance.
  Prevent stale organizer edits from reviving expired invitations. Previously
  excluded legacy participants must accept a new invitation before joining
  with a retained share code.

- Guard scheduled lifecycle transitions against concurrent Event edits so an
  older scheduler tick cannot cancel a session after the organizer resumes it.
- Probe the built wheel in Host CI regardless of its version.

## 0.1.2 — attendance planning candidate

- Add two- and four-week attendance plans and atomic, revision-checked session edits.
- Require signed-in invitees to accept before joining the permanent roster.
  Pending invitations carry no private chat access or reserved seats.
- Retain current members, session opt-outs, attendance and resource bindings.
  Reconcile duplicate invitations and record membership changes in event history.
- Keep card reconciliation running for other events when one event needs repair.

## 0.1.1 — staging acceptance candidate

- New series schedule their first date independently of recurring weekdays.
- The owner and permanent members reserve capacity in future sessions. Invitations
  use no capacity until joined. Individual opt-outs survive restart and retain
  automatic registration for other sessions. Leave is available during pause.
- Upgrades retain imported schedule rules, IDs and past attendance. Untouched future
  native rosters can pick up automatic enrollment if capacity allows. Rows with
  ambiguous membership history retain their recorded roster.
- Revision-checked cancellation retains series, chat and history. Ending a series
  cancels its remaining sessions and keeps its bound chat read-only for members.
- Separate reminder preferences and temporary voice opening time. Reminder claims
  remain reservations. Delivery requires a supported Host integration.
- Public v1 contract IDs, capabilities, SDK 0.3.0 compatibility and storage scope
  are retained. Pair with the reviewed Host Discord adapter for the full UI.

## 0.1.0 — preview

- Native six-table V1 import plans and legacy-ID compatibility aliases.
- Shared Host resource synchronization for persistent chat/card and per-occurrence voice.
- Atomic effect/configuration/participation serialization and separate change-history rows.
- Preserved finite legacy recurrence/end semantics and seconds until explicit conversion.
- Trusted actor ownership, shared full editor fields and occurrence participation collection.

- Portable Event Manager V2 domain and public Skill entry point.
- One-time/weekday recurrence, local-time/DST preview and rolling materialization.
- Revision-safe configuration, membership and occurrence lifecycle.
- Retry-safe create IDs and at-most-once reminder reservations.
- Declarative management collection and shared scheduler registration.
- Conservative read-only V1 reconciliation and offline tests.
- CI packaging and independent prerelease artifact workflow.
