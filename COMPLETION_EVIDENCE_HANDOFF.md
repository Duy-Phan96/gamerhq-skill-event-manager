# Phase 5 completion evidence — unreleased candidate 0.1.8

Owner coordination: [Host #458](https://github.com/Duy-Phan96/GamerHQ/issues/458).
Base: released Event Manager 0.1.7, 9d3657da26d18ebebab226941c6c28c72221d156; independent branch only. Existing SDK 0.3.3, Runtime API 1 and capabilities unchanged. Never merge this qualification branch into the active release or duplicate Phase 4. No automatic publication.

## Proposed policy (owner review required)

The existing occurrence lifecycle is unchanged. For native events only, when
the scheduled occurrence is activated within its actual time window, capture
the historical host, official classification and activation/end times inside
the existing atomic transition. A completed transition at or after the
scheduled end captures its observed completion time only if the host and
classification are unchanged. Existing/legacy active rows without a snapshot,
early transitions, cancellation and expired/deleted events cannot produce
new evidence. No retrospective proof is invented.

The current host must also be the captured historical host and still a member,
and confirm actual attendance explicitly within 72 hours after completion,
before event retirement. Official events recheck existing organizer authority.
No administrator override or reassigned-host award in this initial slice.
This is host attestation, not automatic proof of play or speech. The host
bonus requires explicit successful-hosting confirmation and host inclusion in
actual attendance. The attendance list is a subset of the existing occurrence
roster, never copied automatically. Existing occurrence attendance/history
remain unchanged; the attested receipt is separate immutable evidence.
No modification of historical confirmations or retrospective XP backfill.

## Public additive contracts

All suffixes are .v1; use existing management runtime actor/guild context.
No role flags or guild identity accepted from input.

- completion-preview: eventId, startAt (UTC seconds), eventRevision,
  revision (occurrence). Actor-bound current historical host. Read-only,
  returns participants/previous occurrence attendance and alreadyConfirmed.
- completion-confirm: same reviewed identity/revisions plus attendance (list
  of canonical decimal member IDs) and hostSuccessful (bool). Commits one
  immutable completion receipt + pending index pointer atomically. Exact same
  confirmation retry returns original receipt; contradictory retry conflicts.
- completion-pending: trusted actorless Host only; after (receiptId, optional),
  limit (1–25, default 10). Reads only pending receipts from bounded ordered
  index. Returns receipts and nextCursor. Consumer must revisit from start
  each cycle to retry pending items and handle lexical insertions.
- completion-ack: trusted actorless Host only; receiptId. Atomically marks
  immutable receipt acknowledged and removes pending pointer. Same receipt
  retry is idempotent. Ack only after existing Progression consumer confirms
  all intended award outcomes are terminal. No unconditional ack on errors,
  disabled package or incomplete member verification. Receipt remains forever
  pending or acknowledged; no automatic deletion/retention policy.

Receipt fields: receiptId eventId:startAt, trusted guildId (int), eventId,
startAt, completedAt (UTC seconds), status completed, attendance (canonical
decimal IDs), confirmedHostId (canonical decimal ID or null), official (bool).
Stored confirmation metadata includes actor and timestamp; not exported in
pending feed. No event names, questions, private descriptions or invite tokens.
The companion Host must convert canonical decimal IDs to int, check tenant,
validate exact manifest contract set and use an explicit reviewed cutover time.
Existing participant/host receipt keys remain the XP dedupe identity.
No new event database or separate scheduler. Pending index avoids scanning
acknowledged history; restart redrives pending, and duplicate concurrent
deliveries rely on Progression atomic receipts. No exactly-once external
message claim. Host UI must use existing event action view, no new public
channel or command, and generic Web routes must not expose confirmation or
trusted delivery controls. Both packages and real Host require exact paired
qualification; this initial producer source is not an end-to-end pass.

## Remaining gates
Host attestation UX, trusted pending consumer/ack binding with safe cutover,
real runtime/SQLite two-tenant integration and duplicate/restart tests,
reciprocal team role authority review, owner agreement on 72h and manual
attestation policy, release/backup/capability/live acceptance. No deployment.

## Initial CI
Source commit 3ea7869243a7a3c2b4a169a6d8074d8566da0618 passed all 139 portable tests on Python 3.12 and 3.14, pip check and packaging. Existing installed-wheel checks still asserted the released 0.1.7 version, so both inherited paired jobs failed at package-version assertion before the substantive tests. New candidate branch updates the exact expected package version to 0.1.8; no skipped assertions or changes to released CI.

## Host connection and real dual-Skill qualification
Host canonical #462 at 97bcd37db165a553380f85096c71a7b5a0b73f27; RC21-derived offline-only Host at 94e2a3f8874c6989666b3cc2131aa130a4df5811. Uses actual existing EventActions and Progression sampler, no new command/channel/scheduler. Cutover explicitly provisioned by integration owner, default off. Private CI builds exact Event Manager + public Progression 1d1ae38c83cccb5ed85b0e3ed40e18fbec9d7c1f + checksum-pinned published SDK 0.3.3 and tests actual two-tenant Runtime and SQLite producer/consumer, not synthetic receipt alone. Earlier candidate a819632d38fa117202f8769ed332b96fa2928163 regression CI all pass: 139 portable tests per Python; 172 Host tests +37 subtests and Docker; official pair 199 tests +37 subtests per Python. Dual-Skill qualification pending. No released wheel or protected branch changes.
