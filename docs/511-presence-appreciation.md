# #511 R3/R4 internal foundations (development only)

Parent: [GamerHQ #511](https://github.com/Duy-Phan96/GamerHQ/issues/511); scoped IRM approval: [7648412748](https://github.com/Duy-Phan96/GamerHQ/issues/511#issuecomment-7648412748). Baseline: exact immutable #503 candidate c204e2806cb35299cd60e0d527577d806e2913c3. Not an approved release, no public API or scheduler registration.

## Ownership and security

- Existing Host voice ingress must eventually assert a continuous human observation with unchanged event/occurrence revision and channel generation across endpoints. No retrospective inference, no cached/roster-only evidence. Event Manager is the native durable owner; Progression owns XP award/cap.
- Internal methods only. Host must prove guild/actor, current human membership (no bots), actual resource/chat association and authority before invoking. No arbitrary user/Web access. No legacy fallback without authoritative adapter.
- Provisional fail-closed eligibility: native active occurrence, scheduled bounds, start at/after explicit epoch, authorized voice roster, giver >=3600s, recipient >0s. Exact host interval intersection tracked separately; no final owner shortcut. These bounds, recipient rule, cancellation and post-event window still need product review; not enabled.
- Each observation is at most 60 verified seconds; full snapshots and existing effect-lock CAS protect mutation. Confirmed intervals union across generations and restart. Epoch immutable per presence record; records above 60kB rejected rather than silently discarding evidence. No second database or scheduler.

## Existing tenant-scoped atomic store

`presence.v1:<occurrence>:<member>` holds epoch, normalized confirmed intervals and host intervals. `thanks.v1:<sha256(guild:occurrence:giver:recipient)>` stores immutable accepted evidence and delivery state. `thanks-pending.v1:<receipt>` is a durable pointer. `thanks-stats.v1:<member>` stores given/received/distinct counterpart totals. `thanks-pair.v1:<sha256(giver:recipient)>` records directed counterpart uniqueness across occurrences. All acceptance changes are one CAS transaction; per-recipient commits support explicit partial batch retry without double stats. Pending pages max 25; ack only from future trusted verified terminal XP result. Capped acceptance still persists. No automatic XP or achievement grant in this module.

No retention deletion implemented pending privacy/retention review. Additive keys preserve original records and strict completion v1 receipt shape. Rollback must preserve these keys and prevent any old/new award duplication; actual cross-version restore and tenant-isolation pairing are required before integration. No retroactive XP. New award policy: 5 XP giver, 100 daily cap (UTC accepted day), no recipient XP; LFG 25 / official 50 / host +40 after verified 60 minutes. Progression/source adapter and activation epoch still to implement. Existing voice/XP and #503 behavior unchanged.

## Tests

Portable synthetic store CAS tests exercise gap/restart/generation/transfer, invalid observations, threshold, atomic failure, duplicates, mutual/recurrent thanks, statistics, pending/capped ack, distinct tenants. Actual installed Skill/Host successor pairing and concurrent SQLite restore checks still pending. No new dependencies.


## R4 private projection continuation

`stats` now returns only four validated integer counters (given, received, distinctRecipients, distinctGivers), rejects malformed/inconsistent persisted data, and distinguishes missing record (zero) from corrupt state. Internal `private_appreciation_stats(ctx, {}, verified_human_id=...)` binds current actor and tenant and constructs the ledger using that context's existing scoped storage. The human assertion must be supplied by a trusted Host adapter; Event Manager has no discord.members.read capability. Never accept it from a caller-selected payload. This function is not registered, and there is no public Web or Discord route. No peer identities, event IDs, receipts, new data, awards or configuration. Synthetic two-tenant and current actor tests, malformed data and read-only checks. Host renderer is separate; actual installed route, trusted membership and activation remain gated by Host #511 / IRM transport decision. Achievement thresholds still draft, no extra XP.


## Port to published Event Manager 0.1.9

Exact released tag/main base `994b2037b551789986488d9f660e39c63b7e50f9`. Compared against the original #503 candidate `c204e2806cb35299cd60e0d527577d806e2913c3`: only CI workflow and integration metadata differed. Preserve released #503 domain bytes and transfer only the four additive #511 files from `549e3c4983331cbf3c18218838c1d0f6632dcc4c`. No registered contract, new version/tag, release or live activation. Existing RC26 offline test pins retained; actual new Host adapter and Progression pairing remain pending.


## Legacy completion cutover review (unregistered, development only)

The internal read-only completion_cutover_review.inspect_legacy_completion helper checks existing completion.v1 and completion-pending.v1 from an already trusted, quiesced tenant snapshot. Bounded sorted pages (25 keys/page, maximum 10000 keys across both namespaces); validates existing receipt identity, tenant, exact evidence fields, timestamps, canonical attendance/host and delivery state plus reverse pointer consistency. Counts only: no identities in result, no storage writes, no migration, acknowledgement, configuration, new key or public API. Old/pre-epoch classification uses startAt, not completedAt; reports unreconciled pre-epoch pending work, and both pending and acknowledged post-epoch receipts as blocking conflicts. Orphan/malformed state and budget exhaustion block; storage read/pagination errors fail closed by exception. An exactly complete clean scan returns review-required, never activation permission. Pre-epoch pending reconciliation is conservative proposal; no manual receipt is altered. Quiescence is an internal assertion, not a proof of locking; actual snapshot consistency, old/new producer/consumer exclusivity, retained history completeness, Progression receipt reconciliation and rollback must be established by IRM. Do not call on live storage from this development branch. Existing completion semantics and 72h contract unchanged. No new capability or SDK. Tests use synthetic read-only stores; actual installed SQLite pairing to be qualified separately if needed.
